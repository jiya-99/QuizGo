@echo off
chcp 65001 >nul
cd /d "%~dp0"
set QUIZGO_DB_TYPE=sqlite
echo 正在以【SQLite 模式】啟動 QuizGo 伺服器...
python app.py
pause
