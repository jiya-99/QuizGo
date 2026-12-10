# QuizGo｜CITY QUEST 城市知識冒險

## 一鍵切換資料庫啟動（Windows）

- **SQLite 模式（預設，免開 XAMPP）**：直接雙擊 `start_sqlite.bat`
- **XAMPP MySQL 模式**：
  1. 先打開 XAMPP 控制面板，點擊 **MySQL → Start**。
  2. 直接雙擊 **`start_mysql.bat`**（會自動檢查 `pymysql`、自動建立 `quizgo` 資料庫與所有資料表、執行 `test_mysql.py` 連線測試，通過後自動啟動伺服器）。

啟動後在瀏覽器開啟：`http://127.0.0.1:5050`

## 手動指令啟動（PowerShell / macOS / Linux）

### SQLite 模式
```bash
python app.py
```

### MySQL 模式
```bash
pip install pymysql
python test_mysql.py
```

確認 `[PASS]` 後啟動：
- **Windows PowerShell**：
  ```powershell
  $env:QUIZGO_DB_TYPE="mysql"; python app.py
  ```
- **macOS / Linux**：
  ```bash
  QUIZGO_DB_TYPE=mysql python3 app.py
  ```

## 自動化測試
- 多人連線整合測試（SQLite）：`python test_multiplayer.py`
- XAMPP MySQL 連線與讀寫測試：`python test_mysql.py`
