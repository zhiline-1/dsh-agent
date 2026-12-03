@echo off
cd /d "%~dp0"
title 上传到 GitHub

set REPO=https://github.com/zhiline-1/dsh-agent.git
if defined DSH_TEST_REPO set REPO=%DSH_TEST_REPO%

echo.
echo   ==================================================
echo      把代码上传到 GitHub
echo      目标仓库: %REPO%
echo   ==================================================
echo.
echo   动手前先确认：网页上已经建好了 dsh-agent 仓库。
echo.
echo   还没建？现在去开一个新标签页访问  https://github.com/new
echo       Repository name  填   dsh-agent
echo       下面选  Public
echo       Add a README file  这个勾【不要勾】
echo       Add .gitignore     选 None
echo       点绿色按钮  Create repository
echo.
echo   建好（或已经建好）后，按任意键继续...
pause >nul

git remote remove origin >nul 2>&1
git remote add origin %REPO%

echo.
echo   正在推送，请稍等 10-30 秒...
echo   如果弹出 GitHub 登录窗口，点 "Sign in with your browser"，
echo   浏览器里点一下授权，然后回到这个窗口等它跑完。
echo.

git push -u origin main
if errorlevel 1 goto retry

echo.
echo   [成功] 代码已上传，打开这个地址就能看到：
echo   %REPO%
echo.
echo   演示时把上面这个链接给老师，检查表最后一项就完成了。
echo.
pause
exit /b 0

:retry
echo.
echo   第一次推送被拒绝（仓库里已经有 README 之类的文件）。
echo   正在自动合并远端内容后重试...
git fetch origin main
git merge --allow-unrelated-histories --no-edit -X ours origin/main
git push -u origin main
if errorlevel 1 goto fail

echo.
echo   [成功] 代码已上传，打开这个地址就能看到：
echo   %REPO%
echo.
echo   演示时把上面这个链接给老师，检查表最后一项就完成了。
echo.
pause
exit /b 0

:fail
echo.
echo   [失败] 还是没推上去。请按顺序排查：
echo.
echo     1) 仓库真的建好了吗？浏览器打开 %REPO% 看看是不是 404
echo     2) 弹出登录窗口时被关掉了？重新双击本文件，再来一次
echo     3) 装过代理/VPN 的话先关掉，或者反过来打开再试
echo     4) 还是不行，把这一屏截图发给帮你的人
echo.
pause
exit /b 1
