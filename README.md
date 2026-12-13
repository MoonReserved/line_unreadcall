# line_unreadcall 通知收件匣

> **非官方聲明**：本專案為獨立開發的非官方開源工具，與 LINE 或 LY Corporation 無任何隸屬、合作、授權或背書關係。本程式讀取目前使用者的 Windows 或 macOS 通知預覽，不直接存取 LINE 聊天資料庫、伺服器或私有 API。

**v2.3.1** Windows 收不到 LINE 通知時，點收件匣警語旁的「解決方式」，即可在「說明與授權」自動展開[提醒樣式設定圖](程式/line_unreadcall/web/line-windows-notifications.png)。也可以在說明頁手動展開。Windows 和 Mac 的自動撥號都透過本機 Linphone SDK 強制使用 SRTP，並支援手機指令的加密回覆。[Windows 一鍵啟動](一鍵啟動_for_WINDOWS.cmd) 與 [Mac 一鍵啟動](一鍵啟動_for_MAC.command) 沿用 `format_version: 2`，現有設定與方案可直接使用。

## 在 Windows 啟動

1. 安裝 [Python 3.9 以上完整版本](https://www.python.org/downloads/windows/)，啟用 `py` 或將 Python 加入 PATH。登入電腦版 LINE，在[設定 → 提醒 → 提醒樣式](https://help.line.me/line/desktop/pc?contentId=20011380&lang=zh-Hant)選擇 **Windows** 並開啟訊息預覽。在 Windows「設定 → 系統 → 通知 → LINE」開啟「在通知中心顯示通知」。請使用自己的 Windows 帳號及私人資料夾。
2. 雙擊根目錄的 [一鍵啟動_for_WINDOWS.cmd](一鍵啟動_for_WINDOWS.cmd)。程式先測試 `py -3`，無法使用時改試 `python`，確認版本及所需標準函式庫後開啟本機網頁。舊的 [Windows啟動.cmd](工具/Windows啟動.cmd) 也能使用。結束時在終端機按 **Ctrl+C**。
3. 先保持電話提醒關閉。收到新訊息後按 **Win+N**，確認通知中心還有 LINE 文字預覽，再到收件匣核對來源「Windows 通知中心」、標題和來訊者。只有 LINE 自己的浮動視窗、靜音、預覽隱藏、已清除或兩次掃描之間消失的通知，都可能讀不到。
4. 如需撥號或遙控，請安裝與 Python 位元數相同的[官方 Linphone 桌面版](https://www.linphone.org/)，使用預設的 `Program Files\Linphone\bin\linphone.exe`。登入使用 TLS 的桌面帳號，手機請使用另一個 SIP 帳號，將媒體加密設為 SRTP。到「電話提醒」填入手機 SIP、設定規則並儲存。未安裝時，收件匣仍可使用。程式不會自動下載或安裝任何軟體。

### Windows 實測範圍

| 環境或功能 | 2026-12-13 本機結果 |
| --- | --- |
| 作業系統 | **Windows 11 家用版 26H2，OS 組建 26300.10251，64 位元**，Python 3.11.9。已啟動本機 HTTP 服務並測試收件匣與 API。 |
| LINE 26.4.2.3957 | 提醒樣式改為 Windows 後，從通知中心和收件匣的唯讀快照核對了一般群組及社群通知。社群名稱含方括號時，能分開辨認來訊者和完整社群名稱。兩種識別碼並存的情境使用合成通知測試。 |
| Linphone 6.2.5 | 桌面訊息庫可讀。以合成帳號離線啟動 Liblinphone 5.5.42，確認中文資料夾、音訊裝置、TLS 憑證驗證、強制 SRTP 和 LIME 加密設定。實際 SIP 註冊、手機響鈴及回覆送達尚未驗證。 |
| OpenAI 金鑰 | 已用合成值測試 Windows DPAPI 加解密及刪除，未呼叫付費 API。 |

Windows 以唯讀方式複製 `%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db` 和存在的 WAL／journal 到暫存目錄。整份快照可能含其他應用程式的通知，解析後移除暫存副本。程式只查詢以下兩個完整識別碼的 toast，比對時忽略大小寫，收件匣及 API 的 `app_id` 保留 Windows 登錄的原始值。

- `NAVER.WIN32_LINEwin8_8ptj331gd3tyt!LINE`
- `LINE.RC_x486b4ff3yryg!LINE.RC`

每次最多查詢最近 2,000 筆，每筆 XML 上限 64 KiB。採用[通知 XML 的文字欄位](https://learn.microsoft.com/en-us/windows/apps/develop/notifications/app-notifications/app-notifications-content)，第一行作為標題，後續文字作為內文。Windows 內部資料表或 LINE 識別碼改變時可能無法擷取，可改用下方的[唯讀 JSON 來源](#唯讀-json-來源格式)。

Windows 版 LINE 的 `傳訊者 [群組名稱]` 只會去掉群組名稱最外層的一對方括號。例如 `小明 [[北區]讀書會]` 的來訊者是 `小明`，群組是 `[北區]讀書會`。設定社群提醒時，請照收件匣的「對話或群組」填入完整名稱，指定成員時填入「來訊者」。若括號不成對，程式會保留完整標題，不推測群組。

Windows 會從系統指定的 Program Files 內載入已安裝的 [Liblinphone SDK](https://www.linphone.org/en/liblinphone-voip-sdk/)，並限制原生相依檔搜尋位置。本機版本的 SDK DLL 未簽章，路徑檢查無法證明發行者身分，請從官方管道安裝並保護安裝目錄。移機包不含 DLL。

「接到就打」、關鍵字和 AI 核准的通話共用同一個 SDK 撥號流程。程式會要求 SRTP，通話建立後也會檢查協商結果。無法強制加密或缺少 SDK 時會停止，不會改用桌面版撥號連結。手動撥號的加密設定維持不變。請在「撥號診斷」查看結果。要使用[手機遙控](#手機遙控)，請保持桌面版登入並執行。

### 只檢查環境

在專案根目錄的 PowerShell 執行以下指令。它只顯示來源狀態、預覽筆數及撥號條件，不開瀏覽器、不撥號、不將通知寫入收件匣。

```powershell
.\一鍵啟動_for_WINDOWS.cmd --check
```

- `status: active` 表示來源可讀。`line_previews: 0` 表示此刻沒有解析到預覽，請檢查通知中心與 LINE 預覽設定。
- `native: line_unregistered` 表示找不到相符的 LINE 登錄。若為 `unavailable`，請確認登入帳號、資料庫路徑或改用 JSON。
- 結束碼 0 表示來源、Linphone 訊息庫、桌面版、手機 SIP 與提醒條件通過檢查。Windows 還會檢查 SDK 和帳號設定檔是否存在，`windows_sdk` 會顯示 `found`、`missing` 或 `missing_profile`。缺少其中一項會回傳 1，收件匣仍可使用。檢查時不會載入 DLL、註冊 SIP、撥號或傳訊。

## Mac 出門前檢查清單

**請先確認 Mac 上的 LINE 和 Linphone 都已登入，並讓兩個 App 在背景執行。** 可以將視窗縮到 Dock，請勿按 `Command + Q` 結束程式。

- [ ] **Mac 版 LINE** 已開啟訊息提醒，macOS 也允許 LINE 傳送通知。確認要監看的聊天室沒有靜音，並在收件匣核對一則新訊息的來源為「Mac 通知中心」。
- [ ] **Mac 版 Linphone** 的預設 SIP 帳號已註冊。若要用手機傳送「提醒開啟」或「提醒關閉」，請讓電腦版持續在線，以便即時接收指令。
- [ ] **手機 Linphone** 已登入與電腦不同的 SIP 帳號，網路及來電通知正常。Linphone 官方帳號支援鎖定螢幕時接收來電推播。第三方 SIP 帳號無法使用這項推播服務，請先實測鎖定螢幕後能否響鈴。
- [ ] **Mac** 保持連網且未進入睡眠，執行提醒程式的終端機仍在運作。
- [ ] **電話提醒** 已開啟。若使用 AI 審核，每次重啟程式後都要重新解鎖金鑰。

## 安全須知（資安與隱私架構說明）

本專案採本機優先與最小權限設計，所有程式碼均可直接稽核。以下列出使用者與資安稽核人員關心的金鑰、通知讀取、網路邊界與權限控制機制：

1. **零第三方套件依賴與簽章驗證（供應鏈安全）**
   - 全專案僅使用 **Python 3.9+ 標準函式庫**，不安裝任何 `pip`／`npm` 第三方套件，無自動更新、背景遙測或動態下載執行程式碼之行為。
   - macOS 僅呼叫系統內建 `Security.framework`、`CoreFoundation.framework`，以及使用者自行安裝之官方 `Linphone.app` 內附 `Liblinphone` SDK；載入原生框架前，必先以 `/usr/bin/codesign --verify --deep` 驗證 Belledonne Communications 的 Apple 開發者簽章與 Team OU（`Z2V957B3D6`，見 `程式/line_unreadcall/alerts/linphone_install.py`），未通過驗簽即拒絕載入。

2. **OpenAI API 金鑰存取方式（不落盤明文、不讀取其他密碼）**
   - **Windows** 使用目前登入者的 [DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata) 加密後存入 `資料/憑證/openai.dpapi`（自訂輸出時與本機 API 憑證同目錄）。每次啟動後需在管理頁按「解鎖金鑰」，不會另跳系統授權視窗。同帳號下的其他程式若取得密文，仍可能解密。請勿共用帳號或搬移此檔，換機請重新輸入金鑰。
   - **以下鑰匙圈機制適用於 macOS。**
   - **寫死單一鑰匙圈項目**：透過 `ctypes` 直接呼叫 macOS `Security.framework`（`程式/line_unreadcall/alerts/keychain.py`），查詢、儲存、修改與刪除皆固定指定唯一服務名稱 `line_unreadcall - OpenAI API key` 與帳號名稱 `openai`，寫入前並驗證 `sk-` 金鑰格式。
   - **絕不碰觸其他憑證**：不列舉鑰匙圈項目、不呼叫 `security` 命令列工具、不讀取 `OPENAI_API_KEY` 等環境變數、不讀取瀏覽器／SSH／系統其他密碼，亦絕不將金鑰寫入 `設定/reminder_settings.json`、設定匯出檔、SQLite 資料庫或任何日誌。
   - **空信任清單與每次人工解鎖**：建立鑰匙圈項目時傳入空的受信任應用程式清單（`SecAccessCreate` 空 ACL），不將 Python 加入免提示白名單。每次啟動程式預設為鎖定狀態（設定頁僅以 `read=False` 檢查項目是否存在，不讀取密文）；須由使用者於本機管理頁主動點擊「解鎖金鑰」並於 macOS 系統對話框授權（建議選擇 **僅允許一次**）後，金鑰才會載入行程記憶體。關閉 AI 審核、點擊「鎖定」或結束程式時立即清除記憶體引用；所有 HTTP 端點均不回傳金鑰明文。

3. **通知與本機資料庫讀取方式（唯讀快照、白名單過濾、防覆寫）**
   - **原始來源全程唯讀**：macOS 通知中心資料庫（`~/Library/Group Containers/group.com.apple.usernoted/db2/db`）、iPhone 通知轉送目錄（`group.com.apple.UserNotifications`）與 Linphone 訊息庫（`~/Library/Application Support/linphone/linphone.db`）均以唯讀（`O_RDONLY`）存取。
   - **私有暫存快照隔離**：讀取外部即時 SQLite 時，先將主檔與 `-wal`／`-journal` 複製至私有暫存目錄，再以 `?mode=ro`、`PRAGMA query_only=ON`、`PRAGMA trusted_schema=OFF` 解析（`程式/line_unreadcall/notifications/source_sqlite.py`），不接觸原應用程式的 `-shm` 共享記憶體檔，並防範惡意 SQLite schema／trigger 執行。
   - **Mac App 白名單與解析上限**：僅解析 Bundle ID 為 `jp.naver.line.mac`、`jp.naver.line`（LINE）與 `com.apple.MobileSMS`（訊息）的通知（iPhone 轉送僅讀取 `jp.naver.line` 對應目錄），其他 App 通知內容一律忽略不入庫；二進位 plist 解析設有檔案大小與遞迴深度上限，且不實例化封存類別（`程式/line_unreadcall/notifications/line_watch.py`、`iphone_notifications.py`）。
   - **輸出路徑防護**：啟動前透過 `protect_inputs` 比對真實路徑與檔案 `st_dev`／`st_ino`，禁止輸出檔或設定檔指向上游通知目錄、Linphone 目錄或符號連結（Symlink）。

4. **對外網路連線範圍、抗提示詞注入與 Linphone 憑證邊界**
   - **連線時機**　通知入庫在本機完成。啟用電話提醒或手機遙控時，SDK 會依操作連線至 SIP 及加密私訊服務。未啟用 OpenAI 審核時不會把通知送到 OpenAI。
   - **OpenAI 傳輸最小化與防重導向**：僅在啟用 AI 審核、已解鎖金鑰且命中指定 LINE 人員／群組規則時，將該批通知之必要欄位（時間、來訊者、標題、群組、內文上限 2000 字）以 HTTPS 直連固定官方端點 `https://api.openai.com/v1/responses`（`程式/line_unreadcall/alerts/ai_review.py`）。請求固定設定 `'store': False`（要求供應商不留存審核資料），並強制停用系統代理（`ProxyHandler({})`）與禁止 HTTP 重新導向（`NoRedirect`），防止 Bearer 金鑰或通知內容遭導向第三方。預設系統提示詞要求模型將通知文字視為不可信資料。嚴格 JSON Schema 和 Python 檢查只接受 `{"call":true}` 或 `{"call":false}`。
   - **Linphone 憑證用途與強制加密**　自動撥號與遙控回覆各用獨立程序，以唯讀方式從 Windows 的 `%LOCALAPPDATA%\linphone\linphonerc` 或 Mac 的 `~/Library/Preferences/linphone/linphonerc` 取得對應桌面 SIP 帳號的認證欄位，僅於記憶體組態 SDK 以連線至使用者既有 SIP 伺服器（不寫入專案目錄、不顯示於網頁、亦不傳送至 OpenAI）。連線強制要求 SIP TLS 註冊、語音強制 **SRTP** 媒體加密（無法強制 SRTP 即中止撥號）、手機遙控強制一對一 **LIME 端對端加密**且僅接受設定中之單一手機 SIP 位址（`程式/line_unreadcall/alerts/linphone_sdk.py`、`linphone_call.py`、`linphone_reply.py`）。

5. **本機管理伺服器、檔案權限與部署建議**
   - **僅綁定本機迴路**：HTTP 伺服器僅監聽 `127.0.0.1`（預設埠 `8765`），強制驗證 `Host`（限 `127.0.0.1`／`localhost`）與 `Origin` 標頭以阻擋外部連線、DNS Rebinding 與跨站請求偽造（CSRF），並附帶嚴格 `Content-Security-Policy` 與 `Cache-Control: no-store`（`程式/line_unreadcall/dashboard.py`）。
   - **管理與唯讀 Token 分離**：修改提醒設定與管理金鑰僅限「一鍵啟動」當次於記憶體隨機產生的單次 `ui_key`（32 bytes 亂數，經網址 `#session=` 傳入本機瀏覽器後立即由前端從網址列移除，不寫入磁碟）；落盤的 `資料/憑證/local-api.token` 僅具 `GET /api/v1/status` 與 `GET /api/v1/notifications` 唯讀權限。
   - **檔案權限與防誤傳**：Mac 啟動腳本設定 `umask 077`，本機資料夾以 `0700`、收件匣資料庫與憑證檔以 `0600` 建立。Windows 使用資料夾繼承的存取權限，收件匣與唯讀 Token 未另行加密，請勿放在共用位置。`.gitignore` 與移機包建置腳本（`工具/移機/建立移機包.py`）皆採白名單機制，預設排除 `資料/`、設定 JSON、SQLite、Token、DPAPI 密文、`linphonerc*` 與私人提示詞。
   - **系統權限與帳號隔離建議**：macOS 讀取系統通知中心需授予執行用終端機「完全取用磁碟（Full Disk Access）」權限；若與他人或外部協作程式共用主機，請使用獨立的作業系統帳號執行，並避免將包含真實人員名單、案件資訊或收件匣副本的檔案提交至版本控制系統。

---

Windows 請雙擊 [一鍵啟動_for_WINDOWS.cmd](一鍵啟動_for_WINDOWS.cmd)。Mac 請雙擊 [一鍵啟動_for_MAC.command](一鍵啟動_for_MAC.command)，離開電腦前請核對 [Mac 出門前檢查清單](#mac-出門前檢查清單)。

| 要做什麼 | 去哪裡 |
| --- | --- |
| 查看通知、調整提醒或管理 OpenAI 金鑰 | 啟動後使用瀏覽器的「通知收件匣」與「電話提醒」。 |
| 查看開發者、GNU AGPLv3 授權與第三方條款 | 參閱文末「授權與聲明」、[LICENSE](LICENSE)，或啟動後開啟「說明與授權」。 |
| 確認 Linphone 環境或排查撥號 | 終端機顯示啟動檢查，瀏覽器的「撥號診斷」可隨時重新檢查。 |
| 看設定欄位、手動微調或搬到新電腦 | [設定/](設定/)，先看 [設定/README.md](設定/README.md)。 |
| 檢查通知來源、跑測試或取得移機包 | [工具/](工具/)，診斷在 `工具/診斷/`，移機包在 `工具/移機/`。 |
| 找通知紀錄、來源診斷與本機 API 憑證 | `資料/收件匣/`、`資料/診斷/`、`資料/憑證/`。 |
| 修改程式或與 AI 協作 | `程式/`、`測試/`，先看 [agent.md](agent.md)。 |

## 在這台 Mac 啟動

1. 如果上一版已經在跑，在那個終端機按 **Control-C**。首次啟動會自動將尚留在最外層的舊版檔案搬到分類好的資料夾。雙擊 [一鍵啟動_for_MAC.command](一鍵啟動_for_MAC.command)，終端機會檢查 Python 3.9 以上、Linphone 安裝、手機 SIP 位址、通知條件與本機加密設定，再開啟有設定權限的瀏覽器分頁。
2. 登入 Mac 版 LINE 和 Linphone，確認 LINE 能收到通知、Linphone 的預設帳號已註冊。保持 Mac 清醒並連網，讓兩個 App 和終端機持續執行。
3. 到 **電話提醒** 開啟並儲存。第一次測試可由手機 Linphone 傳送 `提醒開啟`。設定頁會顯示是否已收到。
4. 若要測試直屬主管的即時提醒，將指定人員的撥號方式設為 **接到就打** 並儲存。請該人員傳一則新訊息，確認偵測後手機響鈴。冷靜期內可再傳一則，確認收件匣有收到。測試下一通前，請等通話結束與冷靜期屆滿，再傳新訊息。

電話提醒預設關閉，新增規則的撥號方式預設為「不撥打」。這台 Mac 已儲存的指定人員、手機名稱、SIP 位址及時間設定位於 `設定/reminder_settings.json`。首次啟用、切換規則或重新啟動後，只處理新通知。

**自動撥號**由獨立程序透過官方 Linphone 隨附的 SDK 執行。只要電腦保留有效的預設帳號與認證資料，SDK 就能自行註冊並撥號，無須讓 Linphone 視窗停在前景。若同時使用[手機遙控](#手機遙控)，請保持桌面版 Linphone 執行並登入。

自動通話強制使用 SRTP，請在手機 Linphone 的媒體加密設定選擇 SRTP。從送出邀請起最多等待 40 秒接聽。可從手機掛斷，也可停止收件匣程式來結束通話。Windows 和 Mac 的自動撥號結果顯示在收件匣的「撥號診斷」。

### 撥號診斷

在 **電話提醒** 修改設定後，按 **檢查撥號環境** 或切換到其他分頁，程式會先儲存並套用變更。若 SIP 格式不符、必要欄位未填或儲存失敗，畫面會保留輸入內容並說明原因。OpenAI 金鑰須另外儲存。

在網頁的 **撥號診斷** 確認 Linphone 已安裝、手機 SIP 位址已儲存、LINE 條件已設定。若缺少撥打對象，點 **設定撥打對象** 填入手機帳號。手機帳號是否上線和加密方式可在手機確認。

1. 在電腦版 Linphone 手動撥打同一組手機 SIP 位址。讓手機 Linphone 保持在前景，確認兩端帳號已註冊。
2. 若手動也撥不通，到兩端 Linphone 的設定查看 **媒體加密（Media encryption）**。電腦選未加密而手機要求加密時，可能無法通話。先看手機使用哪種方式，再把電腦設成雙方支援的同一種加密，例如 SRTP、ZRTP 或 DTLS-SRTP。通話加密與私訊加密分別設定。
3. 若手動撥通，回到網頁測試通知觸發。Windows 和 Mac 的「最近一次自動撥號」可查看是否接通、響鈴未接或撥號失敗。若出現撥號失敗，請檢查官方 Linphone 的安裝與預設桌面帳號。Linux 透過撥號連結啟動通話，可在桌面 Linphone 查看通話結果。

### 手機遙控

**Windows 或 Mac 版 Linphone 必須保持登入並持續執行，放在背景即可。** 提醒程式會讀取電腦版 Linphone 收到的新私訊。若已登出或結束 App，手機送出的指令可能無法即時生效。

用設定裡的手機 SIP 帳號，在 **Linphone 的一對一加密對話** 傳送以下任一行給電腦。遠端關閉會取消待處理的 AI 批次，也會保留到下次啟動。

| 訊息 | 行為 |
| --- | --- |
| `提醒開啟` | 開啟電話提醒並回覆「電話提醒已開啟。」 |
| `提醒關閉` | 關閉電話提醒並回覆「電話提醒已關閉。」 |
| 其他文字 | 回覆兩個可用指令和目前的開關狀態 |

只處理設定中手機 SIP 帳號傳來的新加密私訊。訊息回覆以「【LINE 提醒】」開頭。Windows 和 macOS 的回覆端使用 Linphone 隨附的 SDK，以接收帳號的另一個本機裝置身分傳送加密私訊。Linphone 可能顯示新裝置。回覆端的裝置資料存放於 `資料/憑證/linphone-reply/`。撥號端另用 `資料/憑證/linphone-call/`。兩個目錄均應保密，請勿上傳或搬移。Mac 會在載入 SDK 前驗證官方 Linphone 的簽章。若無法建立符合條件的加密私訊，程式會停止回覆，不改傳明文。若伺服器未確認回覆，可從「手機遙控」區塊查看狀態。手機仍可透過原有指令控制開關。

### LINE 通知來源

**建議以 Mac 版 LINE 接收通知，避免只依賴 iPhone 轉送。** 依 [Apple 官方說明](https://support.apple.com/zh-tw/120684)，完成「iPhone 鏡像輸出」設定並允許轉送後，iPhone 需保持開機，但不必放在 Mac 附近。手機帶出門也能轉送通知。

在 Mac 的「系統設定 → 通知 → 允許來自 iPhone 的通知」查看 LINE。若系統顯示該 App 已安裝在這台 Mac 上，就只能接收 Mac 版的通知。此時若電腦版 LINE 已登出或關閉通知，提醒程式就可能漏掉訊息。

Mac 通知中心和 iPhone 轉送來源提供通知預覽。啟用「接到就打」後，程式在該規則的掃描時點偵測到符合的新通知就會請求撥號。

目前依 **macOS 26.5.2（25F84）** 的兩種版面解析。通知提供明確的來訊者或群組欄位時，優先使用該欄位，並保留原始標題供核對。

| 來源 | 通知版面 | 來訊者 | 對話或群組 |
| --- | --- | --- | --- |
| Mac 版 LINE | 標題為 `測試員 [測試群組]` | 測試員 | 測試群組 |
| iPhone 轉送 | 標題為 `測試員`，副標題為 `測試群組` | 測試員 | 測試群組 |

指定人員或群組依通知預覽的完整名稱比對。有群組欄位時優先使用該欄位。來源只提供通知標題時，也可用完整標題比對。若一則通知同時符合已設定的群組和指定人員，使用該群組的規則。群組靜音、預覽未送達或 Mac 睡眠會影響提醒。

## 通知與 API 權限

| 位置 | 存取方式 |
| --- | --- |
| Windows 或 Mac 通知中心、iPhone 轉送與 Linphone 訊息庫 | 原始檔案以唯讀開啟。SQLite 只解析私有暫存快照，包含當時的 WAL，不接觸來源的共享記憶體檔。 |
| `資料/收件匣/notification_messages.sqlite3` | 擷取程式寫入本機收件匣副本。HTML 和協作 API 以唯讀連線查閱副本及既有審核結果。 |
| `設定/reminder_settings.json` | 由啟動檔開啟的本機控制頁可儲存提醒設定。Linphone 指令只改這裡的提醒開關。 |
| OpenAI 金鑰 | 由本機控制頁存入 macOS 鑰匙圈，或使用 Windows DPAPI 加密儲存。協作 API 無法讀取或設定此金鑰。 |

協作程式可從 **API 串接** 複製唯讀 Bearer 金鑰，或讀取本機的 `資料/憑證/local-api.token`。API 位址為 `http://127.0.0.1:8765/api/v1`，提供 `GET /status` 和 `GET /notifications`。舊版領取及寫回審核結果的端點已關閉。

如需只開收件匣，且已有擷取檔，可執行 `./一鍵啟動_for_MAC.command --view-only`。

## 個人、群組與排程

在 **電話提醒** 裡，每個 LINE 群組都可以勾選 **針對整個群組發言**、**針對個別傳訊者**，也可以同時開啟。**每日排程** 可另外設定同樣兩個範圍，依電腦本機時區和通知到達時間判定，支援跨午夜。

指定人員、整個群組和群內傳訊者都可以勾選 **關鍵字過濾**，每行輸入一個關鍵字或一條布林條件（最多 100 行，每行最多 100 字）。程式在本機比對通知內文，英文不分大小寫；只要符合其中任一行條件，就直接請求撥號，該則不送 AI。關鍵字直接填寫即可，**不需要自己加引號**；支援 `AND`（同時包含）、`OR`（包含任一）、`NOT`（排除後方條件），運算子不分大小寫且前後留空白（或緊鄰半形括號），並可用**半形括號 `( )`** 指定優先運算順序（可巢狀，未加括號時依 `NOT` → `AND` → `OR` 判斷；排除條件請寫在同一行，如 `重要 AND NOT 測試`）。群組關鍵字適用於所有成員，個別傳訊者可以額外設定自己的關鍵字。即使個別傳訊者選「不撥打」，命中群組關鍵字仍會撥號。所有規則都受冷靜期限制。

未命中或未啟用關鍵字時，指定傳訊者使用個別的撥號方式，其餘通知使用整個群組的設定。選 **接到就打** 會直接請求撥號，選 **AI 審核判斷撥打** 會交由 AI 決定，選 **不撥打** 則只保留通知。

| 情境 | 設定方式 |
| --- | --- |
| 直屬主管傳訊，偵測後即撥號 | 在指定人員列，或目標群組的 **針對個別傳訊者** 中，為該位主管選擇 **接到就打**。 |
| 群組內只要有人提到「緊急」就撥號，其他訊息略過 | 開啟 **針對整個群組發言**，勾選 **關鍵字過濾**，填入 `緊急`，未命中時選 **不撥打**。 |
| 群組內同時提到「車禍或火災」與「請支援」，且排除「演習、測試」才撥號 | 在 **關鍵字過濾** 填入 `(車禍 OR 火災) AND 請支援 AND NOT (演習 OR 測試)`，未命中時依需求選 **不撥打** 或 **AI 審核判斷撥打**。 |
| 同一群組內，主管提到「回電」也要撥號，其餘主管訊息交給 AI | 另開 **針對個別傳訊者**，在主管的關鍵字填入「回電」，未命中時選 **AI 審核判斷撥打**。主管提到「緊急」或「回電」都會直接撥號。 |
| 主管群組，白天只審核直屬長官 | 日常只開 **針對個別傳訊者**，新增長官並選擇 **AI 審核判斷撥打**。 |
| 同一群組，夜間審核所有成員 | 開啟每日排程，例如 23:00 至 07:00。排程只開 **針對整個群組發言**，撥號方式選 **AI 審核判斷撥打**。 |

只有開啟 OpenAI 審核且選擇 **AI 審核判斷撥打** 時，才會從首次掃到需審核訊息的時刻開始倒數。同一人員或群組內、時間設定相同的通知會一起收集，新訊息不延長倒數。期滿時補掃一次，納入收集期間的後續訊息後整批送審。已收集的通知被讀取或移除後仍會參與這批審核。AI 判定需要來電才請求撥號。

提醒設定檔使用明確的版本標記（`format_version: 2`），不沿用舊版設定格式。啟動時若偵測到舊版或語法不相容的 `設定/reminder_settings.json`，程式仍會正常啟動，並先自動暫停電話提醒以避免誤撥，同時在網頁上方顯示不相容提醒。使用者可於「電話提醒 → 設定方案與一鍵清空」點擊 **一鍵清空設定** 立即恢復為乾淨預設值，也可將不同情境（如平日值班、休假模式）另存為多組設定方案（存放於 `設定/設定檔/`，載入選單與匯入 JSON 皆會提前檢查並提示不相容檔案）。

**共用判定提示詞** 直接顯示目前使用的條件。指定人員、群組和群內傳訊者都可填個別提示詞，留空會由較上層的規則提供。共用欄留空或按 **改用預設** 並儲存，會沿用 [共用預設審核提示詞.txt](設定/共用預設審核提示詞.txt)。

**系統提示詞** 適用於所有 AI 審核，預設唯讀。勾選風險提示後可編輯或還原，儲存後會重新鎖定。自訂時請保留通知僅作為資料的指示與 JSON 格式。Python 只接受 `{"call":true}` 或 `{"call":false}`。額外理由、純文字或非布林值會使該批審核失敗，不觸發撥號。

專案只需要 Python 3.9 以上的標準函式庫。選好模型並儲存 AI 開關後，於「OpenAI 金鑰」新增或更換金鑰，按「解鎖金鑰」，在 macOS 鑰匙圈提示選 **僅允許一次**。停用 AI 或按「鎖定」可立即停用目前的金鑰存取。「刪除金鑰」會移除鑰匙圈項目或 Windows 加密檔。協作 API 和匯出檔均不提供 OpenAI 金鑰。解鎖後，審核程序須在記憶體持有金鑰才能發送請求。若協作者可以修改並執行此程序，或控制你的登入工作階段，應將正式服務與協作放在不同系統帳號，並由你控制正式程式更新。

`.gitignore` 會排除本機提醒 JSON、自訂設定方案（`設定/設定檔/`）、自訂提示詞、通知資料和憑證。共用預設提示詞與空白設定範例可放進 Git。

啟用 AI 審核後，各分頁上方會顯示金鑰狀態。每次重啟程式後，點紅底提示旁的 **前往金鑰設定** 就能找到解鎖按鈕。解鎖完成後，狀態會變成綠色。

## 掃描與 AI 用量

「電話提醒」上方的檢查間隔（1–3600 秒，預設 5 秒）和 AI 收集時間（5–300 秒，預設 30 秒）是共用預設。指定人員、群組和群內傳訊者各有「進階時間設定」。兩個欄位各自繼承。群內傳訊者留空時先沿用群組，群組留空時沿用上方預設。群組時間適用於日常與每日排程，排程內指定的傳訊者也可自行調整。

同一輪到期的規則共用一次通知來源讀取。間隔設為 3600 秒時，該規則的例行掃描每小時一次。AI 期滿補掃不會改變例行掃描時間。群組和成員的間隔不同時，群組關鍵字在兩者的掃描時點都可觸發。若通知在兩次掃描之間出現又消失，就可能漏掉提醒。

「撥號冷靜期」預設 120 秒，可填 5 至 3600 秒，所有對象共用。一次掃描內符合撥號條件的通知合併為一通。冷靜期從嘗試撥號起算，Windows 和 Mac 也會等上一通自動電話結束。**冷靜期內收到的通知只存入收件匣，不撥號、不送審，命中關鍵字也一樣。** 以通知到達時間判斷，冷靜期結束後才掃到也不補撥。

「Token 用量與每月預算」會帶入 GPT‑6 Luna 的標準文字單價，每百萬 tokens 輸入 US$0.10、輸出 US$0.50。月預算預設為 0，仍會記錄用量與估算費用。每批依當時的單價記帳，快取輸入按填入的輸入價估算。變更模型時請一併核對單價。實際費用以 [OpenAI 官方價格公告](https://developers.openai.com/api/docs/pricing) 為準。

程式按電腦本地曆月，在送出前依請求的 UTF-8 大小與最多 400 個輸出 tokens 保守預留金額，收到 API 回報後以實際輸入、輸出 tokens 結算。在電話提醒頁達八成時顯示警示。當剩餘額度不足以預留整批時，略過該批並顯示原因。逾時、程序中斷或缺少用量的請求可能已計費，其預留額保留在原月份。費用是此安裝的本機估算，帳單以供應商為準。

本機帳本在 `資料/收件匣/ai_usage.sqlite3`，僅保存每月統計。移機時若要接續月預算，請先關閉來源與目的端程式，再將該帳本一併移至新安裝。每台電腦各自記帳。

## 搬到其他電腦

要改名或搬移整個專案，請先關閉收件匣和擷取程式，再一起搬動程式、設定與資料。啟動檔會從自己的位置找到專案，設定、收件匣、診斷和憑證都沿用相對於專案根目錄的原位置。搬好後依平台開啟 [一鍵啟動_for_WINDOWS.cmd](一鍵啟動_for_WINDOWS.cmd) 或 [一鍵啟動_for_MAC.command](一鍵啟動_for_MAC.command)。

可在舊電腦的「電話提醒 → 搬移提醒設定」匯出 JSON。在新電腦解壓移機包並啟動後，匯入這份檔案、核對手機及桌面 SIP 帳號，再按「儲存提醒設定」。匯出檔含聯絡人及私人提示詞，請保存在私人位置。換手機只需改手機 SIP。桌面 SIP 可限制手機遙控的接收帳號，撥出帳號由 Linphone 的預設帳號決定。

自訂來源路徑可將 `設定/machine.example.json` 複製為 `設定/machine.local.json`，再填入相對於該 JSON 所在資料夾的路徑。留白使用系統預設。命令列參數優先，使用啟動檔時，命令列的相對路徑從專案根目錄計算。直接執行 Python 時，命令列的相對路徑從當前工作目錄計算。

手動搬移時，解開 `工具/移機/line_unreadcall_portable.zip`，再視需要帶上同版本的 `設定/reminder_settings.json`、`設定/設定檔/` 與 `資料/收件匣/`。搬收件匣前先停止擷取與提醒。每台電腦依本機系統權限讀取通知，OpenAI 金鑰需在新電腦重新填寫，請勿搬移 `資料/憑證/`。可用 `工具/診斷/檢查連線.command` 檢查 Mac 上的通知和 Linphone 來源。

| 系統 | 啟動與資料來源 |
| --- | --- |
| macOS | 雙擊 [一鍵啟動_for_MAC.command](一鍵啟動_for_MAC.command)。自動使用 Mac 通知中心、iPhone 轉送和桌面 Linphone 的預設路徑。如需調整可用 `--db`、`--mirror-dir`、`--linphone-db`。若 Mac 報權限不足，請確認執行用的終端機仍有原先授予的「完全取用磁碟」權限。 |
| Windows | 雙擊 [一鍵啟動_for_WINDOWS.cmd](一鍵啟動_for_WINDOWS.cmd)。預設使用 Windows 通知中心和 `%LOCALAPPDATA%\linphone\linphone.db`。可用 `--db` 和 `--linphone-db` 自訂來源，或指定 `--notification-feed` 改讀 JSON。 |
| Linux | 在本機路徑設定填入 `notification_feed` 後執行 `./一鍵啟動_for_MAC.command`，或使用 `python3 -B 程式/啟動.py --notification-feed <本機來源檔>`。需另行提供唯讀 JSON 及能處理 `sip-linphone:` 的桌面 Linphone，尚未提供系統金鑰儲存。 |

`--settings` 可指定另一份提醒設定。若只搬程式，可在新電腦的 HTML 重新輸入設定。提醒計時、規則和去重與作業系統的通知讀取方式分開。

### 唯讀 JSON 來源格式

系統整合程式每幾秒以原子更換方式提供目前的 LINE 訊息狀態。使用包含時區的 ISO 8601 時間，且 `checked_at` 要在最近 10 秒內。每則訊息維持同一個 `id`。來源可省略 `unread`，舊格式的布林值仍可讀取。

```json
{
  "checked_at": "2026-12-11T12:00:03+08:00",
  "line": [
    {
      "id": "device-message-1",
      "sender": "指定人員",
      "time": "2026-12-11T12:00:00+08:00",
      "conversation": null,
      "body": "請回電"
    }
  ]
}
```

## 測試和參考

Windows 在專案根目錄用 PowerShell 執行測試。全程使用暫存資料與模擬撥號。

```powershell
$env:PYTHONPATH = "程式"
python -X utf8 -B -m unittest discover -s 測試
```

- [執行測試.command](工具/執行測試.command) 使用暫存通知、Linphone 訊息庫與模擬撥號。
- [檢查通知筆數.command](工具/診斷/檢查通知筆數.command) 只取通知筆數，結果另存到 `資料/診斷/`。
- [純文字擷取.command](工具/診斷/純文字擷取.command) 可在終端機顯示和擷取通知。加 `--once` 做單次掃描。
- [Liblinphone SDK 與授權](https://www.linphone.org/en/liblinphone-voip-sdk/)
- [Linux 使用的 Linphone 撥號 URI](https://wiki.linphone.org/xwiki/wiki/public/view/Linphone/URI%20Handlers%20%28Desktop%20only%29/)
- [Liblinphone 加密私訊介面](https://download.linphone.org/releases/docs/liblinphone/latest/c/group__group__chatroom.html)
- [Apple iPhone 通知轉送說明](https://support.apple.com/zh-tw/120684)
- [Linphone 官方常見問題（電腦版通知與手機推播）](https://www.linphone.org/en/faq/)
- [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create)

## 授權與聲明

- **開發者與著作權**：Copyright © 2026 黃郁翔（桃園市政府警察局大溪分局三元派出所所長）。本專案為個人自主開發之自由開源軟體，所列服務機關與職稱僅供標示作者身分，**非屬桃園市政府警察局或任何政府機關委託、發布、背書或維護之官方軟體**，亦不連接任何警政或公務內部系統。
- **開源授權（GNU AGPLv3）**：本程式依自由軟體基金會（Free Software Foundation）發布之 **GNU Affero General Public License 第 3 版**（或依您的選擇之任何後續版本，SPDX：`AGPL-3.0-or-later`）授權釋出；完整英文授權原文請見 [LICENSE](LICENSE)，正式權利義務概以英文原文為準。
- **第三方元件與遠端互動義務（AGPLv3 第 13 條）**：本專案儲存庫與移機包僅散布本專案原始碼，**不封裝、亦不隨附散布** `Linphone.app`、`Liblinphone`、LINE 或 macOS 系統框架；外部軟體由使用者自行自官方管道安裝（依 GNU AGPLv3 與 GPLv3 第 13 條相容條款，本專案之 GNU AGPLv3 與開源版 Liblinphone 相容）。本程式預設僅監聽本機迴路（`127.0.0.1`）；若任何人修改本程式並提供他人透過電腦網路遠端互動，修改版必須依 GNU AGPLv3 第 13 條向所有遠端互動使用者顯著提供免費取得其對應完整原始碼（Corresponding Source）之管道。
- **無擔保聲明（No Warranty）**：本程式係依「現狀（AS IS）」提供，**不附帶任何明示或默示之擔保**（包括但不限於適銷性或特定用途適用性之默示擔保），詳見 [LICENSE](LICENSE) 第 15 至第 17 條。
- **商標聲明**：LINE、LY Corporation、Linphone、Liblinphone、OpenAI、macOS、iPhone、Python 與 SQLite 等名稱與商標分屬其各自權利人所有，本專案與上述公司或組織無隸屬、合夥、授權或背書關係。
