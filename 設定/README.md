# 電話提醒設定

在 **電話提醒** 修改後可按 **儲存提醒設定**。按 **檢查撥號環境** 或切換到其他分頁也會儲存並套用變更，失敗時會停在原頁保留輸入。金鑰須另外儲存。

如需重頭設定，可按 **一鍵清空設定**（或先停止程式再刪除 `reminder_settings.json`）。你也可以在網頁建立多組不同情境的設定方案，檔案會保存在同資料夾下的 `設定檔/<方案名稱>.json`（已排除於 Git 與移機包之外），選單載入或匯入 JSON 前都會提前檢查相容性。需要手動編輯時，先停止程式，再開啟 `reminder_settings.json`，或參考 [reminder_settings.example.json](reminder_settings.example.json) 重新設定。

| 欄位 | 用途 |
| --- | --- |
| `format_version` | 設定檔格式版本標記，目前固定為整數 `2`。相容的小版本更新不改這個值，不必重建設定。缺少標記或格式不符時，啟動會暫停提醒並說明原因。 |
| `enabled` | 電話提醒開關。手機發出的 Linphone 開關指令也會儲存到這裡。 |
| `senders` | LINE 指定人員清單，與通知的來訊者完整比對。 |
| `desktop_sip` | 選填的桌面 Linphone 接收帳號，與手機帳號同時比對。 |
| `poll_seconds` | 檢查新通知的共用間隔，預設 5 秒，可填 1 至 3600 秒的整數。 |
| `lookback_minutes` | 每次檢查往回查看的分鐘數，所有規則共用，可填 1 至 60 的整數。舊設定和方案省略時預設為 20 分鐘。各規則至少涵蓋自己的檢查間隔，且只處理本次啟用或變更設定後的通知。 |
| `input_price`、`output_price` | 每百萬 tokens 的美元單價，最多六位小數。使用預設模型時，舊設定的兩個 0 會帶入標準文字費率，輸入 0.10、輸出 0.50。其他模型的單價須自行填寫。實際費用以 [OpenAI 官方價格公告](https://developers.openai.com/api/docs/pricing) 為準。 |
| `monthly_budget` | 此安裝每月可預留的美元總額，0 代表停用上限。 |
| `groups` | LINE 群組清單。人員和群組同時符合時，優先使用群組規則。 |
| `phone_name` | 介面顯示的手機名稱。 |
| `phone_sip` | 手機在 Linphone 的完整 SIP 位址，也是接收遙控時比對的帳號。可在網頁的「撥號診斷」確認已儲存的設定。 |
| `delay_seconds` | AI 收集通知的共用時間，可填 5 至 300 秒，預設 30 秒。 |
| `cooldown_seconds` | 撥號冷靜期，預設 120 秒，可填 5 至 3600。所有對象共用，從嘗試撥號時起算。依通知到達時間判斷，期間收到的訊息只留在收件匣，不送審、不撥號，命中關鍵字也一樣。 |
| `ai_enabled` | 允許此電腦執行設有 AI 審核的規則。送審仍須解鎖金鑰。 |
| `ai_model` | AI 審核的模型，預設為 `gpt-6-luna`。舊版已退役模型（如 `gpt-5-mini`）視為不相容設定。 |
| `ai_rule` | 網頁自訂的共用判定提示詞。留空時使用 [共用預設審核提示詞.txt](共用預設審核提示詞.txt)。 |
| `ai_system_prompt` | 選填，最多 3000 字。省略或留空時使用程式內建的系統提示詞。網頁預設唯讀，可勾選後自訂。輸出固定為 `{"call":true}` 或 `{"call":false}`，不接受理由。 |
| `sender_prompts` | 個別人員的提示詞，以人員名稱為鍵。 |
| `group_prompts` | 個別群組的提示詞，以群組名稱為鍵。 |
| `sender_policies` | 每位指定人員使用單一 `call_mode`。可填 `immediate`（接到就打）、`ai`（AI 審核判斷撥打）或 `off`（不撥打）。 |
| `group_policies` | 每個群組時段以 `group_enabled` 控制整個群組的通知，以 `members_enabled` 控制個別傳訊者。群組與各傳訊者分別用 `call_mode` 選一種撥號方式。個別設定放在 `members`，以傳訊者完整顯示名稱為鍵，可另填 `prompt`。選填的 `schedule` 含 `start`、`end` 及自己的一套設定。 |

指定人員、群組日常與排程，以及各時段的個別傳訊者，都可在 `call_mode` 旁加入 `"keywords_enabled": true` 和 `"keywords": ["緊急", "(車禍 OR 火災) AND 請支援 AND NOT 測試"]`。預設關閉，停用時可保留清單。啟用時填寫 1 至 100 行條件，每行最多 100 字。關鍵字無須自行加引號，支援 `AND`、`OR`、`NOT`（不分大小寫，前後留空白或接半形括號）及半形括號 `( )` 優先順序（未加括號依 `NOT` → `AND` → `OR` 計算）。通知內文符合任一行條件就直接撥號，英文不分大小寫；未命中時才套用 `call_mode`。

同一群組按通知時間選擇日常或排程規則。整個群組啟用時，群組關鍵字對所有成員有效，個別傳訊者的關鍵字可另外觸發。都未命中時，個別傳訊者開啟且姓名符合者使用自己的撥號方式，其餘通知在整個群組開啟時套用群組設定。傳訊者提示詞留空時，依序套用群組提示詞、共用自訂提示詞或共用預設提示詞。

`delay_seconds` 與 `poll_seconds` 可分別填在各指定人員、各群組或群內 `members` 的個別規則。省略時逐欄繼承，群內傳訊者先看所屬群組，再看共用預設。群組的兩欄同時適用於日常和排程時段。只有 `ai_enabled` 開啟且 `call_mode` 為 `ai` 的規則，才從首次掃到需審核的通知起計時，收集期滿補掃後送審。

**OpenAI 金鑰**在瀏覽器的「OpenAI 金鑰」區塊新增、刪除或解鎖，macOS 存於鑰匙圈，Windows 以目前帳號的 DPAPI 加密存入 `資料/憑證/openai.dpapi`。金鑰不隨設定匯出。

`machine.example.json` 是各電腦來源路徑的範例。建立同資料夾的 `machine.local.json` 後可指定 `db`（Windows 或 Mac 通知中心 SQLite）、`mirror_dir`（iPhone 轉送目錄）、`notification_feed`（使用可攜 JSON 來源）和 `linphone_db`。請填入相對於這份 JSON 的路徑，例如 `../資料/來源/feed.json`。留白時使用系統預設。若有填寫 `notification_feed`，優先使用該 JSON。命令列可用 `--db` 改回本機來源。設定網頁的匯出功能只匯出提醒規則、帳號與計價設定。
