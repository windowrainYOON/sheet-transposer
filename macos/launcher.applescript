-- Sheet Transposer 런처 (stay-open 애플릿)
-- 실행: 백엔드 서버를 띄우고 브라우저를 엶 / 종료: 띄운 서버를 함께 종료
-- __BACKEND_DIR__, __PORT__ 는 build_app.sh 가 치환함

global serverPID

on appURL()
	return "http://127.0.0.1:__PORT__"
end appURL

on run
	set serverPID to ""
	set backendDir to "__BACKEND_DIR__"
	set logFile to (POSIX path of (path to library folder from user domain)) & "Logs/SheetTransposer.log"

	set existingPID to do shell script "lsof -ti tcp:__PORT__ -sTCP:LISTEN || true"
	if existingPID is "" then
		if not (do shell script "test -x " & quoted form of (backendDir & "/.venv/bin/uvicorn") & " && echo ok || echo no") is "ok" then
			display alert "Sheet Transposer" message "백엔드 가상환경을 찾을 수 없습니다:" & return & backendDir & "/.venv" & return & return & "README의 설치 방법을 먼저 실행하세요." as critical
			quit
			return
		end if
		set serverPID to do shell script "cd " & quoted form of backendDir & "; nohup .venv/bin/uvicorn main:app --host 127.0.0.1 --port __PORT__ >> " & quoted form of logFile & " 2>&1 < /dev/null & echo $!"
		set serverReady to false
		repeat 120 times
			try
				do shell script "curl -sf -o /dev/null " & appURL()
				set serverReady to true
				exit repeat
			end try
			delay 0.5
		end repeat
		if not serverReady then
			display alert "Sheet Transposer" message "서버를 시작하지 못했습니다. 로그를 확인하세요:" & return & logFile as critical
			quit
			return
		end if
	end if
	open location appURL()
end run

-- Dock 아이콘을 다시 클릭하면 브라우저 창을 다시 엶
on reopen
	open location appURL()
end reopen

on quit
	try
		if serverPID is not "" then do shell script "kill " & serverPID & " >/dev/null 2>&1 || true"
	end try
	continue quit
end quit
