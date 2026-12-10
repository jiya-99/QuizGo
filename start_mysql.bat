@echo off
chcp 65001 >nul
cd /d "%~dp0"

set QUIZGO_DB_TYPE=mysql
set MYSQL_HOST=127.0.0.1
set MYSQL_PORT=3306
set MYSQL_USER=root
set MYSQL_PASSWORD=
set MYSQL_DB=quizgo

echo 正在檢查 pymysql 套件與 XAMPP MySQL 連線...
python -c "import pymysql" 2>nul
if errorlevel 1 (
  echo 尚未安裝 pymysql，正在為您自動安裝...
  pip install pymysql
)

python test_mysql.py
if errorlevel 1 (
  echo.
  echo [提示] MySQL 連線測試未通過，請先打開 XAMPP 並啟動 MySQL 後再試一次。
  pause
  exit /b 1
)

echo.
echo 正在以【XAMPP MySQL 模式】啟動 QuizGo 伺服器...
python app.py
pause
