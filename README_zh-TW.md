# Woow_podman_hc_watchdog

[English](README.md) | 繁體中文

`podman-hc-watchdog` 讓 rootless podman 的**健康檢查計時器**保持正常。它不是容器：只有一支 Python 程式
和三個 systemd 使用者單元。

## 問題

Podman 4.9 透過 systemd 使用者管理員的私有 socket（`$XDG_RUNTIME_DIR/systemd/private`）建立和移除每個
容器的健康檢查計時器（`<64 位十六進位 id>.timer` 與 `.service`）。如果有東西把這個 socket 檔換掉，而管理員
還在聽舊的、已被刪掉的那個，podman 就會得到 `ECONNREFUSED`：

- 新容器沒有健康檢查計時器，永遠不會回報健康或不健康；
- 已移除的容器留下計時器，每個週期都失敗一次；
- `HealthOnFailure=kill` 沒辦法重啟卡住的容器。

2026 年 11 月在 WOOWTECH 的主機上發生過兩次。找到的原因：`systemd-analyze --user verify`（systemd 255）
會啟動一個測試用的管理員，它也去綁 `$XDG_RUNTIME_DIR/systemd/private`，把正在用的 socket 換掉，留下
一個不會回應的。這個指令只能在 `XDG_RUNTIME_DIR` 指向空的暫存資料夾時執行，quadlet-lib 的 `ql_dryrun`
和本 repo 的 `tests/verify-units.sh` 都是這樣做。`systemctl --user daemon-reexec` 會讓管理員重新綁定
socket，正在執行的服務不受影響。

## 它做什麼

每 2 分鐘（`podman-hc-watchdog.timer`），以及 socket 檔一變動就立刻（`podman-hc-watchdog.path`）：

1. **檢查 socket。** 連 3 次、間隔 2 秒。連不上時，先把當下有哪些程式在跑存到
   `~/.local/state/podman-hc-watchdog/incidents/<時間>/`（私有檔案，用來找出元兇），再執行
   `systemctl --user daemon-reexec`（最少間隔 30 秒、每小時最多 6 次），然後再檢查一次。
2. **對齊計時器。** socket 正常時：
   - *孤兒*：容器已經不在任何 podman 儲存區、也沒有 `conmon` 的健康檢查計時器：停掉它，並清除服務的
     失敗狀態。如果一半以上（而且超過 10 個）看起來都是孤兒，代表是查詢出錯而不是計時器有問題：
     一個都不動。
   - *缺少*：正在跑、有健康檢查、已經跑了 2 分鐘，卻沒有運作中計時器的容器：用 podman 自己的
     `systemd-run` 參數建立計時器，並像 podman 一樣啟動。`HealthOnFailure=kill` 的容器會先跑一次
     `podman healthcheck run`。
   - *空主機*：podman 列不出任何容器、也沒有任何健康檢查單元（例如新裝置）：沒有東西要修，這次執行算
     成功。podman 一個容器都列不出來、卻有健康檢查單元時，一個都不動，這次執行算失敗：這種空清單也可能
     是 podman 看錯了儲存區。podman 本身失敗、或回答裡沒有任何容器 id，這次執行也算失敗。

它只讀 `podman inspect` 的這些欄位：id、狀態、啟動時間、健康檢查指令與週期、失敗時的動作、名稱；
從不讀環境變數（env 型的 secret 就在那裡）。

## 檔案

| 路徑 | 安裝到 |
|---|---|
| `bin/podman-hc-watchdog` | `~/.local/bin/podman-hc-watchdog` |
| `systemd/podman-hc-watchdog.service`（oneshot）、`.timer`、`.path` | `~/.config/systemd/user/` |
| `config/stores.example` | `~/.config/podman-hc-watchdog/stores`（沒有時建立） |

## 安裝

以要看管的 rootless 容器所屬的使用者執行（Ubuntu 24.04、podman 4.9.3、systemd 255、`/usr/bin/python3`）：

```bash
git clone https://github.com/WOOWTECH/Woow_podman_hc_watchdog.git
cd Woow_podman_hc_watchdog
scripts/install.sh
```

只安裝內容不同的檔案（被取代的檔案會先複製到 `~/.local/state/podman-hc-watchdog/backup/<時間>/`），
啟用並啟動計時器和 path 單元，最後跑一次只回報、不更動的 `podman-hc-watchdog --dry-run`。沒有變動時重跑
不會寫任何檔案。選項：`--extra-store 資料夾`、`--no-start`、`--no-smoke`、`--dry-run`、`--yes`（接受，
但不會詢問任何事）。

### 額外的儲存區

只有容器不在看門狗知道的任何儲存區時，計時器才算孤兒。預設儲存區（`~/.local/share/containers/storage`）
一定算。如果還有容器從別的 graph root 執行（`podman --root 資料夾`，例如實驗或還原測試用的儲存區），
要把它列進來，它們的健康檢查計時器才不會被停掉：

```bash
scripts/install.sh --extra-store ~/lab/containers/storage
```

或直接編輯 `~/.config/podman-hc-watchdog/stores`（一行一個路徑，`#` 為註解，可用 `~`）。

## 日常操作

```bash
systemctl --user list-timers podman-hc-watchdog.timer
journalctl --user -u podman-hc-watchdog.service          # 每一次執行
cat ~/.local/state/podman-hc-watchdog/actions.log        # 只記它改過的東西
python3 -I ~/.local/bin/podman-hc-watchdog --dry-run     # 只回報，不更動
```

狀態資料夾裡的 `status.json` 是上一次執行的結果。

## 解除安裝

`scripts/uninstall.sh` 會停止並停用計時器和 path 單元，刪掉單元和程式；加 `--purge` 會連狀態資料夾
（事件紀錄、動作紀錄、備份）和 `~/.config/podman-hc-watchdog` 一起刪。移除之後，socket 再被換掉時就
沒有東西會修復健康檢查計時器。

## 測試

`tests/test_watchdog.py` 在暫存的 HOME、runtime 資料夾和 `/proc` 裡，用假的 `podman`、`systemctl`、
`systemd-run`（`tests/fakecmd.py`）執行程式；`tests/test_install.py` 在暫存資料夾裡跑安裝與解除安裝；
`tests/verify-units.sh` 用暫存的 `XDG_RUNTIME_DIR` 跑 `systemd-analyze --user verify`。CI 另外跑
shellcheck。`tests/fresh-host-e2e.sh`（只在 CI 跑，`.github/workflows/fresh-host.yml`；它會在用完即丟的
runner 上用 sudo）在沒有任何容器的全新 rootless podman runner 上真的安裝，等計時器第一次執行，再檢查
缺少的計時器會被補回、孤兒計時器會被停掉。

## 授權

MIT，見 [LICENSE](LICENSE)。
