# line_unreadcall 協作說明

line_unreadcall 是本機 LINE 通知收件匣，依使用者的規則以 Linphone 撥給手機。一般操作請先讀 [README.md](README.md)。

## 從哪裡修改

| 用途 | 位置 |
| --- | --- |
| 啟動入口 | `一鍵啟動_for_WINDOWS.cmd`（Windows）或 `一鍵啟動_for_MAC.command`（Mac）→ `程式/啟動.py` → `程式/line_unreadcall/dashboard.py` |
| 專案預設路徑 | `程式/line_unreadcall/paths.py` |
| HTML、CSS、JavaScript、OpenAPI | `程式/line_unreadcall/web/` |
| Windows、Mac、iPhone 和 JSON 通知來源、本機收件匣 | `程式/line_unreadcall/notifications/` |
| 平台來源路徑與共用私有 JSON 寫入 | `程式/line_unreadcall/machine.py`、`private_files.py` |
| OS 金鑰儲存、API 呼叫、月預算 | `alerts/keychain.py`、`alerts/windows_vault.py`、`alerts/ai_review.py`、`alerts/usage.py`，均位於 `程式/line_unreadcall/` |
| 提醒設定、直接撥號、Linphone、選用 AI | `程式/line_unreadcall/alerts/` |
| 收件匣查詢、既有審核佇列與逐則提醒結果 | `程式/line_unreadcall/review_api.py`、`程式/line_unreadcall/reminder_history.py` |
| 使用者規則與設定方案 | `設定/reminder_settings.json`、`設定/設定檔/`（皆排除於 Git），欄位見 [設定/README.md](設定/README.md)。 |
| 測試與診斷 | `測試/`、`工具/診斷/`、`工具/執行測試.command` |

## 開發和驗證

- Windows 在專案根目錄執行 `.\一鍵啟動_for_WINDOWS.cmd --check`。PowerShell 設定 `$env:PYTHONPATH = "程式"` 後執行 `python -X utf8 -B -m unittest discover -s 測試`。
- Mac 從專案根目錄執行 `./工具/執行測試.command`。測試以暫存資料庫、合成通知與模擬的 Linphone 呼叫執行。
- `python3 -B 程式/啟動.py --help` 可檢查啟動參數。Mac 上可從已授權的終端機執行 `./一鍵啟動_for_MAC.command --check`，檢查來源連線。
- 啟動時的 Linphone 檢查和管理頁的「撥號診斷」共用 `alerts/linphone_diagnostics.py`。診斷可顯示桌面手動撥號的設定，也會顯示 Windows 和 Mac 的自動撥號方式。診斷本身不觸發撥號。
- `paths.py` 的專案路徑都相對於專案根目錄，執行時由程式位置定位。自訂來源相對於 `machine.local.json` 所在資料夾。修改時保留 `--db`、`--output`、`--settings`、`--mirror-dir`、`--notification-feed` 與 `--linphone-db`。
- 實機檢查時區分「擷取來源可讀」、「Linphone 接到撥號要求」與「手機響鈴」。通知一經偵測，依生效規則的 `call_mode` 選擇直接撥號、AI 審核或不撥打。

- 發布前用 `python3 -B 工具/移機/建立移機包.py` 重建 ZIP，並從解壓後的副本跑測試。新增公開原始碼時同步更新封裝清單。使用 `git check-ignore --no-index` 檢查私有設定與封裝物。
- 新增付費模型呼叫時沿用用量帳本。在發出 HTTP 請求前以交易預留額度，依 API 回報結算。並行批次、取消、逾時與收到格式錯誤的判定都可能影響帳務。

## 程式版本與提醒設定相容性

- 程式版本與設定格式分開管理。修正或新增功能仍可正確讀取現有提醒設定時，只遞增小數點後的程式版號（例如 2.0.0 → 2.1.0），維持整數 `format_version`。同步更新 Python 版號、網頁「說明與授權」、OpenAPI 與 README。
- 相容更新不可要求使用者清空、重建或重新匯入設定。選填欄位缺少時套用預設值，測試更新前的主設定、已存方案和匯入檔都可繼續使用。不得因程式小版本不同而拒絕載入。
- 原則上不為舊格式加入扭曲現行邏輯的相容分支。只有欄位或規則語意確實不相容時，才提高設定格式版號，保留原檔、暫停提醒並說明原因。

## 通知、設定與憑證

- Windows 11 26H2（26300.10251）使用 `notifications/windows_notifications.py` 讀取通知中心的 LINE 預覽。Windows 從系統指定的 Program Files 載入 Linphone SDK，無法強制加密時停止，不可回退到撥號連結，勿將原生 DLL 或桌面帳號資料打包。Windows 金鑰由目前使用者的 DPAPI 保護，僅以暫存檔及合成值測試。
- Windows 和 Mac 通知中心、iPhone 通知轉送及 Linphone 訊息庫屬於原始來源，以唯讀取得。SQLite 解析在私有暫存快照執行。擷取程式把副本寫入 `資料/收件匣/`。
- Mac 通知解析以 macOS 26.5.2（25F84）為準。Mac 版 LINE 的「傳訊者 [群組名稱]」與 iPhone 轉送的標題、副標題分別解析。保留原始標題，明確欄位優先，勿讓兩種來源互套規則。
- Linphone 指令回覆由 `alerts/linphone_reply.py` 使用桌面帳號和隔離的加密裝置資料傳送。SDK 裝置資料在 `資料/憑證/linphone-reply/`。驗證回覆時使用模擬傳送或離線 SDK 測試。
- Windows 與 Mac 自動撥號由 `alerts/linphone_call.py` 使用預設桌面帳號與強制 SRTP。SDK 共用載入與唯讀帳號選取在 `alerts/linphone_sdk.py`。撥號裝置資料在 `資料/憑證/linphone-call/`，撥號程序跟隨本機收件匣關閉。
- 協作憑證僅用於本機 `GET /api/v1/status` 和 `GET /api/v1/notifications`。管理者從啟動檔開啟控制頁後才可修改提醒規則或管理 OpenAI 金鑰。
- Mac 的 OpenAI 金鑰由使用者透過本機控制頁存入 macOS 鑰匙圈，並親自允許解鎖。協作工作一律使用測試替身和合成值驗證金鑰行為，避免把本機憑證、通知明細和真實聯絡人寫進日誌、測試或移機包。
- 使用者運行中的設定可在「電話提醒」儲存、一鍵清空，或另存／切換多組設定方案（`設定/設定檔/*.json`，以 `format_version: 2` 檢查相容性；舊版或不相容設定於啟動時會安全暫停提醒並提示）。手動修改設定檔時先停止程式。搬動專案收件匣前先停止所有存取它的程式，保留 SQLite 本體和仍存在的 WAL、SHM。
- 群組先依通知時間選用日常或每日排程。群組關鍵字適用於所有成員，個別傳訊者可另加關鍵字（支援 `AND`、`OR`、`NOT` 與半形括號布林條件，見 `alerts/keyword_logic.py`）。任一行命中即直接撥號，未命中才依傳訊者優先、群組次之的順序選擇撥號方式。
- 共用預設審核條件可放入 Git。系統提示詞與判定條件分開，網頁預設鎖定系統提示詞並顯示警告。允許自訂文字，`alerts/ai_review.py` 仍須以嚴格 JSON Schema 和 Python 雙重檢查，只接受 `{"call":true}` 或 `{"call":false}`，不得夾帶理由。自訂內容留在本機設定。
- 「電話提醒」有異動時，切換分頁或檢查撥號環境須等待同一個儲存流程成功。失敗時保留表單，勿載入舊值。金鑰操作必須獨立。
- 通知來源依各規則的掃描間隔共用讀取。時間欄位由傳訊者逐欄繼承群組與共用預設。只有啟用的 AI 規則會從首次掃到需審核的通知開始計時，依對象與時間設定分批，期滿補掃後送審。補掃不重設例行掃描時間。
- `lookback_minutes` 為共用回溯時間，預設 20 分鐘。每條規則至少涵蓋自己的掃描間隔，且受 `armed_at` 限制。相同識別碼且內容未變的通知只比對一次，群組關鍵字未命中仍須保留尚未到期的成員規則。補齊內容可替換收集中的通知，不延長倒數或重複送審、撥號。
- 所有規則共用同一撥號入口及冷靜期，每輪掃描最多提出一次撥號。依通知時間排除冷靜期內收到的訊息，包含延遲掃到和命中關鍵字的訊息，僅保留在收件匣。
- 收件匣使用 `reminder_trigger` 與 `reminder_state` 顯示逐則提醒結果。AI 批次和合併通話以本機識別碼關聯，通知內容更新時清除關聯。既有審核佇列的 `state` 與電話提醒分開，協作憑證不提供私人提醒結果。
- 移機包收錄程式、工具、說明、LICENSE、測試與設定範例。實際設定、通知紀錄、診斷及本機憑證留在原電腦，由使用者決定是否搬移。
