# SFTP 收件容器（成員資料傳入）

成員用 SFTP 把已處理好的資料傳進**自己的** staging 目錄，再用 `bio_validate_staged_upload` / `bio_promote_staged_upload` 驗證與提升（流程見 [LAB_MEMBER_ANALYSIS.md](LAB_MEMBER_ANALYSIS.md)）。這個容器是獨立的服務，**只讓成員看到自己的上傳目錄，其他一概看不到**。

## 隔離保證與驗證

| 保證 | 做法 |
|---|---|
| 成員只看得到自己的目錄 | 每人一個帳號，`ChrootDirectory /srv/sftp/<帳號>`；chroot 內只有 `/upload`，是該成員 EP staging 目錄的 bind mount |
| 容器看不到 EP 其他部分 | 只掛載：金鑰目錄（唯讀）、主機金鑰 volume、各成員的 staging 目錄；**不掛**資料庫、鎖、L3、`.env`、他人目錄 |
| 無 shell、無轉送、無密碼 | `ForceCommand internal-sftp`、`AllowTcpForwarding no`、`PermitTTY no`、`PasswordAuthentication no`、只收公鑰 |
| 不能建連結 | `internal-sftp -P symlink,hardlink`；chroot 根目錄 root 擁有且不可寫 |
| 最小權限 | `cap_drop: ALL`，只加 `CHOWN SETUID SETGID SYS_CHROOT`；`no-new-privileges`；記憶體 512 MB、行程 256、1 CPU |
| 只在 Tailscale 位址 | 埠綁定 `<tailscale-ip>:2222`，不綁 `0.0.0.0` |

`tests/test_sftp_isolation.py`（需 Docker，`RUN_DOCKER_TESTS=1`）以真實容器做對抗性驗證：越界路徑、讀他人檔案、跨帳號金鑰、未佈建金鑰、root、shell、轉送、密碼、寫到 `/upload` 以外、符號連結、撤銷。每個「被擋」都配有「合法操作成功」的對照，且已確認拿掉防護後測試會失敗。系統或映像更新後請重跑。

## 管理員：加入成員

1. 請成員產生金鑰並把**公鑰**（`.pub`）傳給你：`ssh-keygen -t ed25519`。只接受 ed25519／ecdsa 單行公鑰；RSA、含 `command=` 等選項的行都會被拒絕。
2. 預覽，再套用（EP 身分須與該成員的 API key 身分一致，這樣 `bio_staging_info` 與驗證才會對到同一個目錄）：

```bash
python scripts/provision_sftp_user.py add --user-id alice@example.org --public-key-file alice.pub
python scripts/provision_sftp_user.py add --user-id alice@example.org --public-key-file alice.pub --apply
```

3. 首次建置映像（改 `docker/sftp/` 後才需重建；從 APFS 建置來源建，原因同主映像）：

```bash
rsync -a docker/sftp/ ~/evo_prism_build/docker/sftp/
docker build -t evo_prism-sftp:20261013 ~/evo_prism_build/docker/sftp
```

4. 啟動或更新（新增／移除成員後都要執行；只會重建 sftp 容器）：

```bash
docker compose -f docker-compose.sftp.yml -f sftp/compose.users.yml up -d --force-recreate sftp
```

   `sftp/` 目錄（公鑰、成員對應、產生的 compose）含成員識別，已加入 `.gitignore`，不進版本控制。
5. 設定 `SFTP_ENDPOINT=<tailscale-ip>:2222`（環境變數）後重啟 EP 服務，成員呼叫 `bio_staging_info` 就會看到自己的 SFTP 帳號、主機與埠。

## 管理員：撤銷成員

```bash
python scripts/provision_sftp_user.py remove --user-id alice@example.org --apply
docker compose -f docker-compose.sftp.yml -f sftp/compose.users.yml up -d --force-recreate sftp
```

撤銷只收回存取權，**不會刪除成員已上傳的資料**。金鑰輪替：用新公鑰再執行一次 `add --apply`。

## 已知限制

- **容量限制不在 SFTP 層強制。** 單次上傳、每人累計與剩餘空間的限制由 EP 在驗證與提升時檢查；上傳進行中仍可能暫時佔用磁碟。請搭配 T10（staging 清理）與磁碟監控。
- 主機金鑰存放在 volume `sftp_host_keys`；刪除該 volume 會讓所有成員看到「主機金鑰已變更」的警告。
- 容器啟動後，Docker 會在 sshd 就緒前就接受連線；自動化腳本請等到 sshd 真的在聽（例如 `ssh-keyscan` 取得主機金鑰）再連。
- 檔案權限位元在 ExFAT 上無效，隔離靠容器的掛載與 chroot，而不是檔案權限。
- 上傳目錄在 ExFAT 的 bind mount 上；容器重啟或 virtiofs 異常時，若發現剛上傳的檔案在驗證時「找不到」，先確認 sshd 已就緒，再重傳（參見 CLAUDE.md 對 virtiofs 的說明）。
