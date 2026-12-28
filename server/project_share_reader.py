from types import SimpleNamespace
from uuid import UUID
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from server.project_shares import router

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def authenticate(request: Request, next_handler):
    if request.method != "GET":
        return JSONResponse({}, status_code=405)
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        return JSONResponse({}, status_code=401)
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=8) as client:
            response = await client.get(
                "http://evo-prism:8000/api/whoami",
                headers={"Authorization": authorization, "Host": "mac-studio.local:8000"},
            )
        if response.status_code != 200:
            return JSONResponse({}, status_code=401 if response.status_code in (401, 403) else 503)
        uid = str(UUID(response.json()["user_id"]))
    except (ValueError, KeyError):
        return JSONResponse({}, status_code=403)
    except httpx.HTTPError:
        return JSONResponse({}, status_code=503)
    request.state.identity = SimpleNamespace(user_id=uid)
    result = await next_handler(request)
    result.headers["Cache-Control"] = "private, no-store"
    return result


app.include_router(router)
