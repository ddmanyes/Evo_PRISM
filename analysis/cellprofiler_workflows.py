"""Owner-scoped workflow versions and CPU-queue compile/import jobs."""

import json
from pathlib import Path
from config import settings
from analysis import stain_quant_ep as sq
from analysis import cellprofiler_bridge as bridge
from analysis.cellprofiler_workflow_bridge import run_compiler
from analysis.tool_registry import register_tool_on_import
from store.factory import get_store
from workflows.workflow import (
    require,
    validate_recipe,
    save_version,
    digest,
    canonical,
    import_bundle,
    parse_cppipe,
)


def owner_root():
    actor = sq._actor()
    root = Path(settings.BIO_DB_ROOT) / "cellprofiler_workflows" / digest(actor.user_id)
    require(all(not p.is_symlink() for p in [root, *root.parents]), "WORKFLOW_STORE_SYMLINK")
    root.mkdir(parents=True, exist_ok=True)
    return actor, root


def read_version(workflow_id, version):
    actor, root = owner_root()
    import re

    require(
        type(workflow_id) is str and re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,63}", workflow_id),
        "WORKFLOW_ID",
    )
    require(type(version) is str and re.fullmatch("[0-9a-f]{64}", version), "WORKFLOW_VERSION")
    record = bridge.read(root / workflow_id / (version + ".json"), root)
    require(
        record.get("workflow_id") == workflow_id
        and record.get("version") == version
        and digest(canonical(validate_recipe(record["recipe"]))) == version,
        "WORKFLOW_RECORD_MISMATCH",
    )
    return record


def list_versions():
    actor, root = owner_root()
    rows = []
    for p in sorted(root.glob("*/*.json")):
        if p.name.endswith(".bundle.json"):
            continue
        if len(rows) >= 1000:
            raise ValueError("WORKFLOW_LIST_LIMIT")
        r = read_version(p.parent.name, p.stem)
        rows.append(
            {
                "workflow_id": r["workflow_id"],
                "version": r["version"],
                "parent_hash": r["parent_hash"],
                "compiled": (p.parent / (r["version"] + ".bundle.json")).is_file(),
            }
        )
    return rows


def save_draft(workflow_id, recipe, parent_hash=None):
    actor, root = owner_root()
    return save_version(root, workflow_id, recipe, parent_hash)


def clone(workflow_id, version, new_id):
    source = read_version(workflow_id, version)
    return save_draft(new_id, source["recipe"])


def exported(workflow_id, version):
    record = read_version(workflow_id, version)
    actor, root = owner_root()
    bundle = bridge.read(root / workflow_id / (version + ".bundle.json"), root)
    require(
        bundle["recipe"] == record["recipe"]
        and bundle["recipe_sha256"] == version
        and digest(bundle["cppipe"]) == bundle["cppipe_sha256"],
        "COMPILED_EXPORT_MISMATCH",
    )
    parse_cppipe(bundle["cppipe"])
    return bundle


def compile_params(args):
    public = {k: v for k, v in args.items() if k not in ("requested_by", "_job_id", "_lease_owner")}
    require(
        set(public) in ({"workflow_id", "version"}, {"workflow_id", "bundle"}),
        "WORKFLOW_COMPILE_FIELDS",
    )
    if "bundle" in public:
        b = public["bundle"]
        require(
            type(b) is dict
            and set(b)
            == {"schema", "recipe", "cppipe", "recipe_sha256", "cppipe_sha256", "binding_policy"},
            "IMPORT_BUNDLE",
        )
        require(
            len(canonical(b).encode()) <= 262144
            and b["schema"] == "ep-cp-portable/v1"
            and b["binding_policy"] == "external-caller-only",
            "IMPORT_BUNDLE_VERSION_SIZE",
        )
        require(
            digest(canonical(b["recipe"])) == b["recipe_sha256"]
            and digest(b["cppipe"]) == b["cppipe_sha256"],
            "IMPORT_HASH_MISMATCH",
        )
        validate_recipe(b["recipe"])
        parse_cppipe(b["cppipe"])
        # Validate id before publishing any job or writing a version.
        import re

        require(
            type(public["workflow_id"]) is str
            and re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,63}", public["workflow_id"]),
            "WORKFLOW_ID",
        )
    else:
        read_version(public["workflow_id"], public["version"])
    return public


@register_tool_on_import(
    tool_name="bio_compile_cellprofiler_workflow",
    version="1.0.0",
    description="離線固定CP編譯與驗證portable workflow；不執行影像分析。",
    backfill_on_return=False,
)
def compile_workflow(args):
    actor, root = owner_root()
    require(args.get("requested_by", actor.user_id) == actor.user_id, "WORKFLOW_OWNER")
    p = compile_params(args)
    store = get_store()
    job_id = args.get("_job_id")
    lease_owner = args.get("_lease_owner")
    bridge.assert_lease(store, job_id, lease_owner, actor.user_id)
    recipe = validate_recipe(
        p["bundle"]["recipe"]
        if "bundle" in p
        else read_version(p["workflow_id"], p["version"])["recipe"]
    )
    bridge.daemon_ready()
    folder = bridge.new_attempt()
    bridge.atomic_json(
        folder / "ep-attempt.json",
        {"owner": actor.user_id, "queue_job_id": job_id, "kind": "workflow_compile"},
    )
    manifest = {"schema": "ep-cp-workflow-job/v1", "job_id": folder.name, "recipe": recipe}
    verified = run_compiler(
        folder, manifest, store=store, job_id=job_id, lease_owner=lease_owner, user_id=actor.user_id
    )
    expected = verified["bundle"]
    if "bundle" in p:
        import_bundle(
            p["bundle"], lambda candidate: expected["cppipe"] if candidate == recipe else ""
        )
    bridge.assert_lease(store, job_id, lease_owner, actor.user_id)
    version = digest(canonical(recipe))
    dest = root / p["workflow_id"] / (version + ".json")
    if dest.exists():
        require(read_version(p["workflow_id"], version)["recipe"] == recipe, "VERSION_CONFLICT")
    else:
        save_draft(p["workflow_id"], recipe)
    target = root / p["workflow_id"] / (version + ".bundle.json")
    if target.exists():
        require(bridge.read(target, root) == expected, "COMPILED_BUNDLE_CONFLICT")
    else:
        with target.open("x") as f:
            f.write(canonical(expected) + "\n")
    return {
        "workflow_id": p["workflow_id"],
        "version": version,
        "attempt_id": folder.name,
        "state": "COMPILED",
        "execution": "COMPILE_ONLY",
        "validation": verified["validation"],
    }


def execute_compile_workflow(args):
    return json.dumps(compile_workflow(args), ensure_ascii=False)


def bind_run(workflow_id, version, bindings):
    """Merge only compiled supported recipe into separate source bindings."""
    recipe = exported(workflow_id, version)["recipe"]
    require(
        type(bindings) is dict
        and set(bindings)
        <= {
            "sample_id",
            "mask_sample_id",
            "ring_sample_id",
            "source_analysis_id",
            "series",
            "z",
            "t",
            "roi",
            "channels",
        },
        "RUNTIME_BINDING_FIELDS",
    )
    require(
        [c["id"] for c in bindings.get("channels", [])] == recipe["input_channels"],
        "CHANNEL_BINDING_ORDER",
    )
    require(not recipe["advanced"], "WORKFLOW_RUN_ADVANCED_UNSUPPORTED")
    if recipe["object_source"]["mode"] == "segmentation":
        require(not recipe["provided_objects"], "SEGMENTATION_WITH_PROVIDED_OBJECTS")
        require(
            not ({"mask_sample_id", "ring_sample_id"} & set(bindings)),
            "SEGMENTATION_REJECTS_MASK_BINDINGS",
        )
    else:
        require(
            recipe["provided_objects"] in (["nucleus"], ["nucleus", "ring"]),
            "OBJECT_BINDING_UNSUPPORTED_USE_NUCLEUS_RING",
        )
        require(
            ("ring_sample_id" in bindings) == ("ring" in recipe["provided_objects"]),
            "RING_BINDING_MISMATCH",
        )
    result = dict(bindings)
    result.update(
        intensity=recipe["measurements"]["intensity"], shape=recipe["measurements"]["shape"]
    )
    if recipe["processing"]:
        result["processing"] = recipe["processing"]
    if recipe["object_source"]["mode"] == "segmentation":
        result["object_source"] = recipe["object_source"]
    return result


@register_tool_on_import(
    tool_name="bio_run_cellprofiler_workflow",
    version="1.0.0",
    description="執行已編譯的本人CellProfiler流程版本，保留版本來源。",
    backfill_on_return=False,
)
def run_workflow(args):
    actor, _ = owner_root()
    require(args.get("requested_by", actor.user_id) == actor.user_id, "WORKFLOW_OWNER")
    p = {k: v for k, v in args.items() if k not in ("requested_by", "_job_id", "_lease_owner")}
    require(set(p) == {"workflow_id", "version", "bindings"}, "WORKFLOW_RUN_FIELDS")
    bound = bind_run(**p)
    for key in ("requested_by", "_job_id", "_lease_owner"):
        if key in args:
            bound[key] = args[key]
    from analysis import cellprofiler_ep as cp
    from analysis.cellprofiler_workflow_context import workflow_source

    bundle = exported(p["workflow_id"], p["version"])
    token = workflow_source.set(
        {
            "workflow_id": p["workflow_id"],
            "version": p["version"],
            "cppipe_sha256": bundle["cppipe_sha256"],
            "execution": "RECIPE_REBUILT_WITH_VALIDATED_BINDINGS",
        }
    )
    try:
        return cp.run_cellprofiler(bound)
    finally:
        workflow_source.reset(token)


def execute_run_workflow(args):
    return json.dumps(run_workflow(args), ensure_ascii=False)
