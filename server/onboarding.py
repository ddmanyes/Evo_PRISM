"""Public EP agent onboarding and private authenticated identity endpoint.

/setup/agent and the checksummed installer carry no credentials. Students enter
Keys through local hidden prompts; /api/whoami uses the existing auth middleware.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse

router = APIRouter()

_BASE_URL_PLACEHOLDER = "__EP_BASE_URL__"


def _base_url(request: Request) -> str:
    """成員實際連進來的 origin，例如 ``http://192.168.0.164:8000``。

    直接用請求自身的 host 產生指令，避免寫死位址——這正是 lcdda 那次把舊的
    <tailscale-ip> 印在安裝指南上、成員照抄後只會逾時的根因。
    """
    value = str(request.base_url).rstrip("/")
    parts = urlsplit(value)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", parts.netloc)
    ):
        raise HTTPException(status_code=400, detail="Invalid installation origin")
    try:
        _ = parts.port
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid installation port") from None
    return value


SETUP_SCRIPT = r"""#!/bin/sh
# Compatibility launcher: no Key arguments. Student enters Key privately in installer.
set -eu
EP_BASE="__EP_BASE_URL__"
if [ "$#" -gt 0 ]; then
    echo 'Do not pass your Key in arguments. Open the EP agent installation link.' >&2
    exit 2
fi
command -v python3 >/dev/null 2>&1 || { echo 'Python 3.11+ required'; exit 1; }
python3 - "$EP_BASE" <<'EP_PY'
import hashlib, json, os, pathlib, sys, urllib.request
if sys.version_info < (3, 11):
    raise SystemExit("Python 3.11+ required")
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise SystemExit("Redirect refused")
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
base = sys.argv[1]
with opener.open(base + "/setup/manifest.json", timeout=20) as r:
    manifest = json.load(r)
with opener.open(base + "/setup/client.py", timeout=20) as r:
    data = r.read(200000)
if hashlib.sha256(data).hexdigest() != manifest["installer_sha256"]:
    raise SystemExit("Installer checksum mismatch")
folder = pathlib.Path.home() / ".ep-setup"
folder.mkdir(mode=0o700, exist_ok=True)
path = folder / "client.py"
if path.is_symlink():
    raise SystemExit("Installer symlink refused")
path.write_bytes(data)
os.chmod(path, 0o600)
os.execv(sys.executable, [sys.executable, str(path), "--discover"])
EP_PY
printf '\nGive your agent this link to finish setup: %s/setup/agent\n' "$EP_BASE"
"""


JOIN_PAGE = """<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Evo PRISM — 實驗室成員連線</title>
<style>
  :root { color-scheme: light; }
  body { margin: 0; padding: 2rem 1.25rem 4rem;
         font: 15px/1.7 -apple-system, "Helvetica Neue", "PingFang TC", sans-serif;
         color: #1c1f23; background: #fbfbfa; }
  main { max-width: 760px; margin: 0 auto; }
  h1 { font-size: 1.6rem; margin: 0 0 .25rem; }
  .sub { color: #6b7280; margin: 0 0 2rem; }
  h2 { font-size: 1.1rem; margin: 2.2rem 0 .6rem; padding-top: 1.2rem;
       border-top: 1px solid #e5e7eb; }
  h2 .n { display: inline-block; min-width: 1.6rem; height: 1.6rem; margin-right: .5rem;
          border-radius: 50%; background: #1c1f23; color: #fff; text-align: center;
          font-size: .85rem; line-height: 1.6rem; }
  pre { background: #1c1f23; color: #f3f4f6; padding: .9rem 1rem; border-radius: 8px;
        overflow-x: auto; font-size: 13px; line-height: 1.55; }
  code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  p code, li code { background: #eceae5; color: #1c1f23; padding: .1rem .35rem;
                    border-radius: 4px; font-size: .9em; }
  table { border-collapse: collapse; width: 100%; margin: .8rem 0; font-size: 14px; }
  th, td { border: 1px solid #e5e7eb; padding: .45rem .6rem; text-align: left; }
  th { background: #f3f4f6; }
  .note { background: #fff8e1; border-left: 3px solid #f5b000; padding: .7rem .9rem;
          border-radius: 0 6px 6px 0; margin: 1rem 0; }
  .ok { background: #ecfdf5; border-left: 3px solid #10b981; padding: .7rem .9rem;
        border-radius: 0 6px 6px 0; margin: 1rem 0; }
  footer { margin-top: 3rem; color: #6b7280; font-size: 13px; }
</style>
</head>
<body>
<main>
  <h1>Evo PRISM 連線設定</h1>
  <p class="sub">實驗室 Wi-Fi 直連，不需要 Tailscale、不需要 VPN。全程約兩分鐘。</p>

  <div class="ok">
    <strong>你已經通了。</strong>這一頁是 Evo PRISM 主機本身發出來的，看得到它就代表
    你的電腦連得到服務，位址是 <code>__EP_BASE_URL__</code>。
  </div>

  <h2><span class="n">1</span>拿到你自己的 key</h2>
  <p>向管理員索取。key 長得像 <code>epk_</code> 開頭的一長串字元，<strong>一人一把</strong>，
     所有呼叫都會以這把 key 記在稽核日誌裡。</p>
  <ul>
    <li>不要轉傳給同學、不要貼在群組或 Issue、不要截圖。</li>
    <li>請你本人手貼，<strong>不要叫 AI 幫你讀或幫你貼</strong>。</li>
    <li>遺失或外流立刻回報，管理員撤銷後即時失效，再發新的給你。</li>
  </ul>

  <h2><span class="n">2</span>開啟安裝助手</h2>
  <p>向管理員取得新版 EP 安裝助手（可信 USB 或 HTTPS 分享），完整解壓縮後開啟，只需輸入個人 Key。</p>
  <p>支援 Claude Code、Claude Desktop 與 Codex。助手內含執行環境及 EP 憑證，使用內網 HTTPS；不需要 Tailscale 或另裝系統憑證。舊 HTTP 安裝下載已停用。</p>
  <h2><span class="n">3</span>確認完成</h2>
  <p>設定完成後重新載入客戶端，再請 agent 呼叫
     <code>bio_sample_list</code>。設定寫入與客戶端成功載入會分開回報。</p>
  <p>EP 安全連線由助手的本機 bridge 管理：<code>https://mac-studio.local:18443/mcp/</code>。</p>

  <h2><span class="n">4</span>你能做什麼</h2>
  <p><a href="/regulation">轉錄調控與多組學專區</a> · <a href="/regulation/guide/EP-user-guide.pdf">功能與數據範本手冊 PDF</a> · <a href="/regulation/guide/EP-data-templates.zip">下載數據範本</a></p>
  <table>
    <tr><th>角色</th><th>即時查詢</th><th>排隊分析</th><th>看得到誰的紀錄</th></tr>
    <tr><td><code>viewer</code></td><td>可以</td><td>不可以</td><td>自己的</td></tr>
    <tr><td><code>analyst</code></td><td>可以</td><td>可以</td><td>自己的</td></tr>
    <tr><td><code>admin</code></td><td>可以</td><td>可以（可直跑）</td><td>全部</td></tr>
  </table>
  <p>查詢類工具直接回應。重量分析一律用 <code>bio_submit_analysis</code> 送佇列，CPU 與
     GPU worker 各自單件執行，再用 <code>bio_job_status</code> 追進度——送出後可以關掉
     agent，跑完結果會留在系統裡。<code>requested_by</code> 由你的 key 決定，
     參數填別人的名字不會生效。</p>

  <h2><span class="n">5</span>連不上時依序查這三件事</h2>
  <ol>
    <li><strong>網路可達性</strong>：這一頁還打得開嗎？打不開就是沒在實驗室 Wi-Fi 上
        （或連到訪客網路／開了用戶端隔離），不是服務壞了。症狀通常是「一直轉、最後逾時、
        沒有任何錯誤訊息」。</li>
    <li><strong>key</strong>：安裝器回 <code>HTTP_401</code> 就是 key 沒登記或已撤銷，
        重試同一把不會變好，請找管理員。</li>
    <li><strong>agent 沒重啟</strong>：設定寫進去了但沒完全重開，client 不會重讀。</li>
  </ol>

  <div class="note">
    這是實驗室內網服務，走未加密的 HTTP。請只在實驗室網路使用，不要把 key 帶到
    外部網路或公開場所的 Wi-Fi 上輸入。需要在校外用請另外找管理員開通。
  </div>

  <footer>Evo PRISM · 問題回報給管理員，只附客戶端名稱與錯誤碼，不附 Key、設定或備份。</footer>
</main>
</body>
</html>
"""


def render_setup_script(base_url: str) -> str:
    """把成員實際連進來的 origin 填進安裝腳本。"""
    return SETUP_SCRIPT.replace(_BASE_URL_PLACEHOLDER, base_url)


def render_join_page(base_url: str) -> str:
    """把成員實際連進來的 origin 填進說明頁。"""
    return JOIN_PAGE.replace(_BASE_URL_PLACEHOLDER, html.escape(base_url, quote=True))


@router.get("/join", response_class=HTMLResponse)
async def join_page(request: Request) -> HTMLResponse:
    """成員自助說明頁（公開，不含 secret）。"""
    return HTMLResponse(render_join_page(_base_url(request)))


@router.get("/setup.sh", response_class=PlainTextResponse)
async def setup_script(request: Request) -> PlainTextResponse:
    """macOS/Linux 用戶端設定腳本（公開，不含 secret）。"""
    raise HTTPException(
        status_code=410, detail="Use the trusted EP setup package; HTTP bootstrap retired"
    )


@router.get("/api/whoami")
async def whoami(request: Request) -> JSONResponse:
    """回報這把 key 對應的身分與權限（由 web_app 的 API 驗證 middleware 保護）。

    成員與 setup.sh 的驗收入口：回 200 表示 key 有效，並說出「你是誰」。
    不回放 key、不回放 hash。
    """
    from server.auth import current_identity
    from server.identity import Role

    identity = getattr(request.state, "identity", None) or current_identity()
    return JSONResponse(
        {
            "user_id": identity.user_id,
            "role": identity.role.value,
            "can_query": True,
            "can_queue_analysis": identity.permits(Role.ANALYST),
            "can_run_directly": identity.role is Role.ADMIN,
        }
    )


_SETUP_DIR = Path(__file__).parent


@router.get("/setup/agent", response_class=PlainTextResponse)
async def agent_setup(request: Request) -> PlainTextResponse:
    raise HTTPException(status_code=410, detail="Use the trusted EP setup package")


@router.get("/setup/manifest.json")
async def setup_manifest(request: Request) -> JSONResponse:
    raise HTTPException(status_code=410, detail="HTTP installer distribution retired")


@router.get("/setup/client.py", response_class=PlainTextResponse)
async def setup_client() -> PlainTextResponse:
    raise HTTPException(status_code=410, detail="Use the trusted EP setup package")


_DOWNLOADS = Path(__file__).parent / "static" / "setup-downloads"
_PACKAGES = {"macos": "EP-Setup-macOS-universal.zip", "windows": "EP-Setup-Windows-x64.zip"}


@router.get("/install", response_class=HTMLResponse)
async def install_download_page() -> HTMLResponse:
    return HTMLResponse("""<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<title>EP 安裝助手</title><main><h1>EP 安裝助手</h1>
<p>請向管理員取得新版安裝助手，解壓縮並開啟後輸入 Key。</p></main></html>""")


@router.get("/install/download/{platform}")
async def download_installer(platform: str) -> FileResponse:
    raise HTTPException(status_code=410, detail="Use a trusted transfer from your administrator")


@router.get("/install/manifest.json")
async def installer_manifest() -> FileResponse:
    raise HTTPException(status_code=410, detail="Public installer distribution retired")
