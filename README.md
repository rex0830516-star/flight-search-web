# 直航特價機票查詢網站

多人共用的查詢網頁：選出發機場、目的地、去回程星期幾、查詢期間和預算，按「查詢」就會在**新分頁**即時列出所有低於預算的直航來回票。結果網址可以分享（保留 2 小時）。

資料來源：
- **Aviasales 快取**（Travelpayouts API）：快，約 10–40 秒
- **Google Flights 即時查詢**（fast-flights）：每次最多實際查 300 組「日期 × 機場」
  - 先試查每條航線，沒有直飛的整條略過（記 24 小時）
  - 優先查 Aviasales 沒資料的日期
  - 6 小時內任何人查過的組合直接共用結果，不佔次數

## 部署到 Render（免費）

### 1. 上傳到 GitHub
新建一個 repo（例如 `flight-search-web`），把這個資料夾的所有檔案上傳：
`app.py`、`search.py`、`requirements.txt`、`render.yaml`、`README.md`、`static/style.css`、`templates/index.html`、`templates/result.html`

### 2. 建立 Render 服務
1. 登入 https://dashboard.render.com → **New +** → **Blueprint**
2. 選剛剛的 repo → Render 會讀 `render.yaml` 自動設定
3. 它會要你填 **TP_TOKEN** → 貼上 Travelpayouts 的 API token
4. 按 **Apply / Deploy**，等 3–5 分鐘

（如果沒有 Blueprint 選項：New + → **Web Service** → 選 repo，然後手動填：
Build Command `pip install -r requirements.txt`、
Start Command `gunicorn app:app --workers 1 --threads 16 --timeout 120`、
Instance Type 選 **Free**、Environment 加 `TP_TOKEN` 和 `PYTHON_VERSION=3.12.7`）

### 3. 打開網址
部署完成後，頁面上方會有 `https://flight-search-xxxx.onrender.com`，把這個網址分享給朋友就能用。

## 可調整的環境變數（Render → Environment）
| 名稱 | 預設 | 說明 |
|---|---|---|
| `TP_TOKEN` | （必填） | Travelpayouts API token；沒填就只能用 Google |
| `GF_MAX_QUERIES` | 300 | 每次查詢最多實際查幾組 Google（調高會更慢、更容易被擋） |
| `GF_CACHE_HOURS` | 6 | Google 結果共用幾小時 |
| `MAX_ACTIVE` | 3 | 全站同時執行的查詢數，其他人會排隊 |
| `PER_IP_HOURLY` | 20 | 每個 IP 每小時最多查幾次 |

## 注意
- Render 免費方案閒置 15 分鐘會休眠，**第一次打開要等約 1 分鐘**喚醒。
- Google Flights 查詢是非官方方式，Render 的伺服器 IP 有可能被 Google 限速；被擋時結果頁會提示，Aviasales 結果不受影響。
- 價格不一定含托運行李；Google 價格依匯率換算，可能有些差距。點卡片可到訂票頁確認。
- 這個網站和原本的 GitHub 自動通知系統是**分開的**，兩個可以同時使用。
