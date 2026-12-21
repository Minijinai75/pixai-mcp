# PixAI MCP

在本機透過官方 [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) 的 FastMCP 伺服器呼叫 PixAI API v2。使用 stdio，無需開放連接埠。需要 Python 3.11 以上。

分享專案時只需分享原始碼。每位使用者請在自己的裝置上設定自己的 PixAI API 金鑰，生圖費用由該金鑰所屬帳戶支付。

## Windows 快速安裝

解壓縮後，在含有 `pyproject.toml` 的專案根目錄開啟 PowerShell。用以下指令建立虛擬環境、安裝套件、建立參考圖資料夾並顯示 Python 的完整路徑。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
New-Item -ItemType Directory -Force "$HOME\PixAI\references" | Out-Null
(Resolve-Path .\.venv\Scripts\python.exe).Path
```

macOS 或 Linux 可使用以下指令。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install .
mkdir -p "$HOME/PixAI/references"
echo "$PWD/.venv/bin/python"
```

## 連接 MCP 用戶端

在支援本機 stdio 的用戶端中新增伺服器。把下方 `command` 換成剛才取得的完整路徑。Windows 的 JSON 路徑也可使用正斜線。若用戶端採用其他設定格式，填入相同的啟動命令與兩個引數即可。

```json
{
  "mcpServers": {
    "pixai": {
      "command": "C:/Projects/pixai-mcp/.venv/Scripts/python.exe",
      "args": ["-m", "pixai_mcp"]
    }
  }
}
```

先用 `list_models(recommended_only=true)` 確認工具可用。這個呼叫不連網，也不用金鑰。直接在終端機執行 `python -m pixai_mcp` 會等待 MCP 訊息，不會顯示互動選單。

### 金鑰

從 [PixAI API Keys](https://pixai.art/profile/edit/api) 取得金鑰，讓用戶端把它作為環境變數 `PIXAI_API_KEY` 傳給伺服器。優先使用用戶端的秘密管理功能。若用戶端允許繼承環境，可從同一個 PowerShell 視窗啟動已完全結束的用戶端。以下輸入會遮蔽內容，僅設定目前處理程序及其子程序的環境。

```powershell
$secret = Read-Host "PixAI API key" -AsSecureString
$env:PIXAI_API_KEY = [System.Net.NetworkCredential]::new("", $secret).Password
Remove-Variable secret
```

部分用戶端會過濾繼承的變數，請在其環境變數允許清單加入 `PIXAI_API_KEY`。不用時可執行 `Remove-Item Env:PIXAI_API_KEY` 清除目前視窗的設定。請勿把金鑰貼到對話、工具參數、命令列、設定檔或 Git。伺服器不讀取 .env，沒有接收金鑰的工具參數。只有 PixAI API 收到 Bearer 標頭，圖片儲存服務不會收到。

## 五個工具

| 工具 | 用法 | PixAI v2 路徑 |
| --- | --- | --- |
| `list_models` | 可傳 keyword、size（2–50）、offset。取回可用的 model_version_id。沒有金鑰時可匿名查詢公開模型。 | GET /generation-model/search，usageType=MODEL |
| `upload_reference` | 讀取參考資料夾內的單一檔名，回傳 media_id。兩個 POST 都使用 isEphemeral=true。 | POST /media/image/upload-url → PUT 原始檔案 → POST /media/image/register |
| `generate_image` | 必填 prompt。每次只建立一筆任務，回傳 task_id、status 等。**可能扣點**。 | POST /image/create |
| `get_task` | 傳入 task_id。max_checks 預設 1，最多 40。完成時讀取 media_ids。 | GET /task/{id} |
| `download_image` | 傳入一個 media_id，按 ID 配對，下載 PUBLIC 原圖並回傳本機絕對路徑。 | GET /media/batch?ids=… → GET 原圖 |

數字 ID 都要用字串傳遞，避免精度流失。生圖採用模型搜尋結果中的 `latestAvailableVersionId`，在工具中名為 `model_version_id`。若值為 null，請改選有可用版本的模型。

### 參考圖生圖範例

1. 將 `reference.png` 放到家目錄下的 `PixAI/references`，呼叫 `upload_reference`，參數為 `{"filename":"reference.png"}`。
2. 呼叫 `generate_image`，將下方示例 ID 換成上一步取得的 media_id。純文字生圖時省略 reference_media_ids。

```json
{
  "prompt": "Keep the hairstyle and face of the first reference. Draw a watercolor portrait under cherry blossoms.",
  "model_version_id": "2024383379556065549",
  "aspect_ratio": "9:16",
  "size": "1k",
  "reference_media_ids": ["1943547603237249965"],
  "batch_size": 1
}
```

3. 用回傳的 task_id 呼叫 `get_task`，例如 `{"task_id":"123456789","max_checks":10}`。若達到次數上限仍在排隊，可稍後查詢同一個 task_id。
4. 狀態為 completed 時，對每個 media_ids 項目呼叫 `download_image`，例如 `{"media_id":"987654321"}`。PixAI 不會永久保留成品，請及早下載。

### 模型與檔案

預設採官方快速入門的 Tsubaki.3、1:1、1k、單張。可選 1.5k，batch_size 可選 1 或 4，也可以指定 seed。參考圖最多 3 張，兩邊都須小於 4000 px。使用參考圖或 Flash 時請省略 negative_prompt。

| 支援參考圖的模型 | model_version_id |
| --- | --- |
| Tsubaki 3.5 | 2084181602237314823 |
| Tsubaki 3.5 Flash | 2088487252071792482 |
| Tsubaki.3 | 2024383379556065549 |
| Tsubaki.3 Flash | 2050048243034896798 |

本機限用 PNG、JPEG、WebP 靜態圖片，單檔上限 32 MiB、3200 萬像素。上傳保留原始檔案與中繼資料。上傳前請自行檢查照片中的定位資訊。預設位置可透過環境變數指定為其他絕對路徑。

| 環境變數 | 預設位置 | 行為 |
| --- | --- | --- |
| PIXAI_REFERENCES_DIR | ~/PixAI/references | 僅接受直接位於資料夾內的檔案，拒絕符號連結與跨目錄路徑 |
| PIXAI_DOWNLOADS_DIR | ~/PixAI/downloads | 下載時建立資料夾，產生唯一檔名，不覆蓋現有圖片 |

### 輪詢和失敗處理

同一個伺服器處理程序共用一把鎖，從上次查詢結束起算至少 1.5 秒。建立任務後首次查詢也會等待。多個獨立程序不共用計時器，建議每個帳號開一個程序。

只有成功回傳 waiting 或 running 且仍有查詢次數時才繼續。completed、failed、cancelled、任何 HTTP 錯誤（包括剛建立後的 404）、逾時或無法解析回應都會停止。不自動重送，也不跟隨重新導向。若提交生圖時逾時，PixAI 可能已受理並扣點，請先確認帳戶中的任務紀錄。用戶端若有獨立的自動重試功能，請一併關閉。

## 開發與測試

在已安裝套件的虛擬環境執行 `python -m unittest discover -s tests -v`。測試使用模擬 HTTP 回應和官方 MCP stdio 用戶端，無需帳戶或點數。開發時可用 `python -m pip install -e .`。

依據 [PixAI 完整文件](https://platform.pixai.art/llms-full.txt) 與 [OpenAPI v2](https://platform.pixai.art/openapi-spec.v2.yaml)（2026-12-22 核對）。離線推薦清單是文件快照，線上搜尋結果則由 PixAI 即時提供。
