"""Compiler-only bridge using existing queue lease, cancellation and safe IO."""

import time
from pathlib import Path
from analysis import cellprofiler_bridge as bridge
from workflows.workflow import (
    require,
    validate_recipe,
    parse_cppipe,
    canonical,
    digest,
    import_bundle,
)

REQUIRED = {
    "status.json",
    "portable.cppipe",
    "recipe.json",
    "bundle.json",
    "validation.json",
    "input-manifest.json",
}


def verify_compiler_output(folder, manifest, manifest_digest):
    out = Path(folder) / "output"
    hashes = bridge.read(out / "artifact-hashes.json", out)
    require(type(hashes) is dict and set(hashes) == REQUIRED, "COMPILER_ARTIFACT_SET")
    for name, expected in hashes.items():
        require(bridge.sha(bridge.safe(out / name, out)) == expected, "COMPILER_ARTIFACT_HASH")
    state = bridge.read(out / "status.json", out)
    require(
        state.get("schema") == "ep-cp-workflow-status/v1"
        and state.get("status") == "PASS"
        and state.get("job_id") == manifest["job_id"]
        and state.get("manifest_sha256") == manifest_digest
        and state.get("execution") == "COMPILE_ONLY",
        "COMPILER_STATUS",
    )
    require(bridge.read(out / "input-manifest.json", out) == manifest, "COMPILER_INPUT_RECEIPT")
    recipe = validate_recipe(bridge.read(out / "recipe.json", out))
    require(recipe == manifest["recipe"], "COMPILER_RECIPE")
    text = bridge.safe(out / "portable.cppipe", out).read_text()
    parsed = parse_cppipe(text)
    validation = bridge.read(out / "validation.json", out)
    require(
        validation.get("job_id") == manifest["job_id"]
        and validation.get("recipe_sha256") == digest(canonical(recipe))
        and validation.get("cppipe_sha256") == digest(text)
        and validation.get("validation") == "SERVER_REBUILT"
        and validation.get("execution") == "COMPILE_ONLY",
        "COMPILER_VALIDATION",
    )
    require(
        validation.get("modules") == [m["name"] for m in parsed["modules"]],
        "COMPILER_MODULE_RECEIPT",
    )
    bundle = bridge.read(out / "bundle.json", out)
    # Expected text comes from verified fixed compiler job, not the incoming bundle.
    import_bundle(bundle, lambda candidate: text if candidate == recipe else "")
    return {
        "bundle": bundle,
        "validation": validation,
        "hashes": hashes,
        "attempt_id": manifest["job_id"],
    }


def run_compiler(folder, manifest, *, store, job_id, lease_owner, user_id, timeout_seconds=90):
    folder = Path(folder)
    require(
        folder.parent == bridge.spool_root().absolute() and folder.name == manifest["job_id"],
        "ATTEMPT_IDENTITY",
    )
    require(
        not (folder / "ready.json").exists() and not (folder / "output").exists(), "ATTEMPT_EXISTS"
    )
    bridge.assert_lease(store, job_id, lease_owner, user_id)
    bridge.atomic_json(folder / "manifest.json", manifest)
    original = bridge.sha(bridge.safe(folder / "manifest.json", folder))
    bridge.atomic_json(
        folder / "ready.json", {"manifest_sha256": original, "timeout_seconds": timeout_seconds}
    )
    start = time.monotonic()
    try:
        while True:
            bridge.assert_lease(store, job_id, lease_owner, user_id)
            require(
                bridge.sha(bridge.safe(folder / "manifest.json", folder)) == original,
                "MANIFEST_MUTATED",
            )
            p = folder / "broker-status.json"
            if p.exists():
                state = bridge.read(p, folder)
                require(
                    state.get("status") in {"RUNNING", "PASS"},
                    "COMPILER_BROKER_FAILED:" + str(state.get("status")),
                )
                if state["status"] == "PASS":
                    require(
                        state.get("job_id") == folder.name
                        and state.get("manifest_sha256") == original
                        and state.get("exit_code") == 0,
                        "COMPILER_BROKER_IDENTITY",
                    )
                    return verify_compiler_output(folder, manifest, original)
            require(time.monotonic() - start < timeout_seconds + 30, "COMPILER_TIMEOUT")
            time.sleep(0.5)
    except BaseException as exc:
        bridge.cancel(folder, exc)
        raise
