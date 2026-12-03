@echo off
cd /d "%~dp0"
title dsh Agent

set PY=python
%PY% --version >nul 2>&1
if errorlevel 1 goto nopython

set MENU=%1
if not "%MENU%"=="" goto dispatch

:show
cls
echo.
echo   ==============================================
echo      dsh Agent  --  命令行 AI 助手
echo   ==============================================
echo.
echo      [1]  自检（密钥 / 模型通道 / 网络）
echo      [2]  探测能用的模型（报 503 时跑这个）
echo      [3]  测试搜索 web_search
echo      [4]  测试抓取 web_fetch
echo      [5]  开始聊天   ← 平时用这个
echo      [6]  跑单元测试
echo      [7]  自检（跳过证书校验，报 SSL 错误时用）
echo      [8]  生成诊断报告（发给老师）
echo      [9]  切换模型供应商（换 key / 换公司）
echo      [10] 测试图片搜索（返回图片直链）

echo      [0]  退出
echo.
set "MENU="
set /p MENU=  请输入编号后回车: 
if not defined MENU exit /b 0

:dispatch
if "%MENU%"=="1" goto selftest
if "%MENU%"=="2" goto models
if "%MENU%"=="3" goto search
if "%MENU%"=="4" goto fetch
if "%MENU%"=="5" goto chat
if "%MENU%"=="6" goto tests
if "%MENU%"=="7" goto selftest_insecure
if "%MENU%"=="8" goto report
if "%MENU%"=="9" goto provider

if "%MENU%"=="10" goto images
if "%MENU%"=="0" exit /b 0
echo   没有这个编号，按任意键重选。
pause >nul
set MENU=
goto show

:selftest
echo.
%PY% run.py --selftest
goto done

:selftest_insecure
echo.
echo   （本次窗口内已关闭证书校验，仅用于学校/公司代理网络）
set DSH_INSECURE_SSL=1
%PY% run.py --selftest
goto done

:models
echo.
%PY% run.py --models
goto done

:search
echo.
set "Q="
set /p Q=  输入搜索关键词: 
%PY% run.py --search "%Q%"
goto done

:fetch
echo.
set "U="
set /p U=  输入网址（含 https://）: 
%PY% run.py --fetch "%U%"
goto done

:chat
echo.
%PY% run.py
goto done

:tests
echo.
%PY% -m unittest discover -s tests -t . -v
goto done

:report
echo.
set DSH_INSECURE_SSL=1
%PY% run.py --report
goto done

:provider
echo.
%PY% switch_provider.py
goto done

:images
echo.
set "IQ="
set /p IQ=  输入图片关键词: 
%PY% run.py --images "%IQ%"
goto done

:nopython
echo.
echo   [错误] 没找到 python 命令。
echo   请先安装 Python 3.10 以上版本，安装时勾选 Add Python to PATH。
echo   下载地址: https://www.python.org/downloads/
echo.
pause
exit /b 1

:done
echo.
echo   ----------------------------------------------
pause
set MENU=
goto show
