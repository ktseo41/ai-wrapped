# AI Wrapped

내 컴퓨터에 남은 AI 코딩 에이전트 기록(Claude Code, Codex, Gemini CLI, Grok 등)을 집계해, 음악 앱 연말결산 같은 세로 스토리 카드 HTML 한 장으로 만들어 주는 프롬프트입니다.

실행 파일 없이 읽을 수 있는 프롬프트(`prompt.md`)와 스타일 템플릿만 들어 있습니다. 로그를 읽는 집계 스크립트는 에이전트가 `prompt.md` 의 규칙대로 그때그때 짜서 실행합니다.

## 사용법

1. **첫 메시지 복사**: 저장소를 받은 뒤 설정 페이지(`index.html`)를 브라우저로 열어 옵션을 고르고 첫 메시지를 복사합니다. (웹에 공개되면 그 주소를 엽니다.) 이 페이지는 서버로 아무것도 보내지 않습니다.
2. **에이전트 실행 후 붙여넣기**: 빈 폴더를 만들고 그 폴더에서 AI 코딩 에이전트를 실행한 뒤 복사한 메시지를 붙여 넣습니다. 집계 실수를 줄이려면 상위 모델과 높은 추론 수준(`high`)을 권장합니다.
   ```
   mkdir "$HOME/ai-wrapped" && cd "$HOME/ai-wrapped"
   claude --model opus --add-dir "$HOME"     # 실행 후 /effort high
   ```
3. **결과 열기**: 끝나면 `ai-wrapped-<연도>/index.html` 을 브라우저로 엽니다. 9:16 세로 카드 12–18장이 만들어지며, 빼거나 고칠 곳은 에이전트에게 말하면 다시 만듭니다.

다른 기기 합치기, 웹 채팅 내보내기, 세로 영상(MP4) 변환, 권한 설정 등 자세한 내용은 [`prompt.md`](prompt.md)를 보세요.

## 개인정보

- **집계는 내 컴퓨터에서**: 기록을 읽어 숫자로 모으는 일은 내 컴퓨터에서 도는 스크립트가 하며, 대화 원문을 외부 서비스로 보내지 않습니다.
- **클라우드 모델 사용 시**: 에이전트가 클라우드 모델이면 에이전트가 읽는 일부(형식을 익히려고 보는 기록 몇 줄, 집계 숫자, 카드에 넣을 몇 마디)가 그 모델 회사(Anthropic, OpenAI, Google 등)로 전송되고 해당 회사의 데이터 정책을 따릅니다.
- **밖으로 보내기 싫다면**: 로컬 모델로 실행하세요. 다만 작은 모델은 집계 실수가 늘 수 있습니다.
- 인증 파일(`auth.json`, `.credentials.json` 등)과 키는 열지 않도록 지시돼 있으며, 결과 HTML에는 원문 대화나 외부 CDN·분석 스크립트가 들어가지 않습니다.

## 템플릿

- **Swiss Grid** (`templates/swiss-grid.md`): 기본 스타일. 격자, 빨강·검정·흰색, 미니멀 테크노
- **Neon Pulse** (`templates/neon-pulse.md`): 형광 그라디언트, 굵은 숫자, 신스팝
- **Terminal Noir** (`templates/terminal-noir.md`): 터미널·CRT 감성, 타이핑 연출, 신스웨이브
- **Editorial Paper** (`templates/editorial-paper.md`): 잡지 특집호 느낌, 종이 질감, 로파이 피아노

직접 스타일을 적을 때는 `templates/custom-template.md` 를 씁니다.

## 파일 구성

| 경로 | 내용 |
|---|---|
| `index.html` | 설정 페이지. 옵션을 고르면 에이전트에 붙여 넣을 첫 메시지를 만듦 |
| `prompt.md` | 에이전트가 따르는 본 프롬프트 |
| `templates/` | 스타일 템플릿 4종과 사용자 정의 양식(`custom-template.md`) |
| `examples/sample-stats.json` | 지어낸 값으로 만든 집계 데이터 예시 |
| `LICENSE` | MIT 라이선스 |

## 라이선스

[MIT 라이선스](LICENSE)입니다. 배경음악으로 퍼블릭 도메인·CC0 녹음을 쓸 때는 각 녹음의 라이선스를 따르며, 출처 주소와 라이선스를 `coverage.md` 와 마지막 카드 각주에 적습니다.
