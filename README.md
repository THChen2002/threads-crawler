# Threads Crawler

Threads 搜尋頁爬蟲 — 自動滾動搜尋結果頁，擷取貼文資訊，篩選時間內的中文貼文，並透過 LINE 推播通知。

## 功能

- 以 Playwright 模擬瀏覽器滾動 Threads 搜尋頁，擷取貼文（作者、時間、內容、連結）
- 篩選時間內發布的貼文
- 透過 Gemini API 判斷是否為中文貼文（未設定則用 Unicode 判斷）
- 將結果透過 LINE Push Message 推播

## 環境變數

在專案根目錄建立 `.env` 檔案：

```env
# [必要] Threads 登入狀態（base64 編碼的 Playwright storage state JSON）
THREADS_LOGIN_STATE=...

# [選填] Gemini API Key（用於 LLM 中文判斷，未設定則用 Unicode 判斷）
GEMINI_API_KEY=your_gemini_api_key

# [選填] LINE 推播（兩者皆設定才會啟用）
LINE_CHANNEL_ACCESS_TOKEN=your_line_channel_access_token
LINE_USER_ID=your_line_user_id
```

### 取得 `THREADS_LOGIN_STATE`

執行登入輔助腳本，會開啟瀏覽器讓你手動登入，完成後自動將登入狀態寫入 `.env`：

```bash
python get_login_state.py
```

## 本機執行

### 安裝依賴

```bash
pip install -r requirements.txt
playwright install chromium
```

### 直接執行

```bash
python main.py
```

### 以 HTTP 伺服器執行（functions-framework）

```bash
functions-framework --target=entry_point --port=8080
```

觸發爬蟲：

```bash
curl http://localhost:8080
```

## Docker 執行

### 建置映像

```bash
docker build -t threads-crawler .
```

### 啟動容器

```bash
docker run --rm -p 8080:8080 --env-file .env threads-crawler
```

觸發爬蟲：

```bash
curl http://localhost:8080
```

## 自訂搜尋關鍵字

修改 `main.py` 中的 `KEYWORDS` 列表：

```python
KEYWORDS = [
    "python",
    "程式設計",
    "claude code",
    "line bot",
    "n8n",
    "AI應用規劃師",
]
```

## 專案結構

```
threads-crawler/
├── main.py              # 主程式（爬蟲、篩選、推播）
├── get_login_state.py   # 登入輔助腳本（取得 THREADS_LOGIN_STATE）
├── requirements.txt     # Python 依賴
├── Dockerfile           # Docker 建置設定
├── .env                 # 環境變數（不入版控）
└── README.md
```
