# 직무별 AI 면접 연습실

직무와 질문을 선택해 음성으로 답변하고 근거가 있는 피드백을 받는 면접 연습 프로젝트입니다.

## Windows에서 처음 실행하기

저장소를 내려받아 프로젝트 루트에서 PowerShell을 엽니다. Python 3.11이 설치되어 있어야 합니다.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

활성화가 막혀 있으면 아래처럼 가상환경의 Python을 직접 실행할 수 있습니다. 먼저 하드웨어에 맞는 [PyTorch 설치 명령](#step-1-개발-환경과-로컬-검색)을 하나 선택하고 나머지 의존성을 설치합니다.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

질문·평가 기준·기록 조회, 데이터베이스 초기화, 자동 테스트는 API 키 없이 실행할 수 있습니다. Realtime 음성이나 OpenAI 평가를 사용하려면 로컬 .env에 OPENAI_API_KEY를 설정합니다.

새 환경에서는 SQLite 스키마 버전 1~3을 적용하고 ChromaDB 기본 컬렉션을 초기화합니다. 기존 DB에 적용할 때는 먼저 로컬 백업을 만듭니다.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m interview_foundation migrate --create --db data/answer_dataset.sqlite3
.\.venv\Scripts\python.exe -B -X utf8 -m interview_foundation init
.\.venv\Scripts\python.exe -m uvicorn main:app --reload
```

1. 브라우저에서 [면접 설정 화면](http://127.0.0.1:8000/)을 엽니다.
2. **QA 및 소프트웨어 테스트**, **AI**, **사무**, **인성** 중 하나를 선택합니다. 각 분야에는 질문이 5개씩 있습니다.
3. **면접 질문**을 고르고 **선택한 질문** 영역의 본문과 난이도를 확인합니다.
   필요하면 **스피커 설정**과 **마이크 설정**에서 사용할 장치를 고르고 소리·입력 수준을 테스트합니다.
4. 준비·답변 시간을 고르고 **연습 시작**을 누른 다음, 브라우저의 마이크 접근을 허용합니다.
5. 질문 재생이 끝나면 준비 시간이 시작됩니다. 답변 시작 안내가 끝나면 답변 타이머와 마이크 입력이 시작됩니다.
6. **마이크 입력 중**에 말하면 실시간 자막이 표시됩니다. 시간이 0이 되거나 **답변 종료**를 누르면 남은 전사를 처리합니다. 시간이 0이 되면 종료 안내 음성도 재생합니다.
7. **최종 답변 수정**에서 오타나 잘못 인식된 문장을 고칩니다. **음성 인식 원문 보기**로 확정된 전사와 비교할 수 있습니다.

질문 목록은 [GET /api/questions](http://127.0.0.1:8000/api/questions)에서 확인할 수 있습니다.
질문 음성 재생은 프로젝트 루트의 `.env` 또는 실행 환경에 등록된 `OPENAI_API_KEY`를 사용합니다.
FastAPI가 OpenAI Realtime 세션을 만들고, 브라우저는 같은 WebRTC 연결에서 질문 음성을 받고 답변 시간에만 마이크 음성을 보냅니다. 전사 원문과 수정본은 현재 연습 화면에 보관됩니다.

오디오 장치 선택은 현재 브라우저에 저장됩니다. 출력 장치 선택을 지원하지 않는 브라우저는 Windows 기본 스피커를 사용합니다. 마이크 설정의 입력 테스트는 브라우저 안에서만 실행됩니다.

## 음성 명령

준비 시간이나 답변 시간에 **음성 명령**을 누르고, 안내가 뜨면 명령을 말한 뒤 **명령 보내기**를 누릅니다. 듣기 시작 후 7초가 지나면 자동으로 보냅니다. **명령 취소**도 사용할 수 있습니다.

- 준비 시간에는 “질문 다시 읽어 줘”, “답변 시작할게”를 사용할 수 있습니다.
- 답변 시간에는 “답변 끝낼게”를 사용할 수 있습니다.

명령 처리 중에는 타이머와 답변 마이크가 일시 중지됩니다. 음성은 별도 WebRTC 세션으로 전송되며, Realtime이 요청한 기능을 현재 단계에서 사용할 수 있을 때만 실행합니다. 질문을 다시 읽거나 명령이 실행되지 않으면 남은 시간부터 이어집니다. 같은 기능을 화면 버튼으로도 사용할 수 있습니다.

## 평가 기준 및 RAG 근거

질문을 선택하거나 답변을 확인할 때 **평가 기준 보기**를 누르면 오른쪽 패널에서 문항별 배점과 만점·부분 점수 기준을 확인할 수 있습니다. 질문 아래 **이 질문의 참고 자료**를 펼치면 해당 문항의 RAG 검색 결과와 원문 링크가 나타납니다. 평가 결과에는 각 항목에서 실제 사용한 출처가 표시됩니다.

- `data/rubrics.json`의 고정 기준은 `GET /api/questions/{question_id}/rubric`에서 조회합니다. 질문 ID와 기준 버전은 이후 평가 결과를 비교할 때 사용합니다.
- `POST /api/questions/{question_id}/evidence`는 `data/knowledge.json`에서 직무와 질문에 맞는 요약을 고르고, 질문과 요약의 임베딩 유사도 순으로 최대 3개를 반환합니다.
- 임베딩에는 등록된 면접 질문과 참고 자료만 사용합니다. 기존 OpenAI API 키를 사용하며, 생성된 벡터는 서버 실행 중 재사용합니다. 결과가 부족하거나 검색에 실패하면 화면에 상태를 표시합니다.

## 에이전트 답변 평가

연습을 마치고 최종 답변을 검토한 뒤 **답변 평가**를 누릅니다. `POST /api/questions/{question_id}/evaluation`은 선택한 질문의 기준과 RAG 근거를 다시 확인하고, 수정란에 제출한 텍스트로 평가합니다.

1. `Agent_a`가 검색된 자료를 평가 기준에 연결합니다.
2. `Agent_b`가 기준별 점수와 감점 이유를 작성합니다. 서버가 배점 범위, 답변 인용, 출처 ID를 검증하고 총점을 계산합니다.
3. `Agent_c`가 검증한 채점 결과를 바탕으로 개선 방향과 답변 예시를 작성합니다.

면접 화면의 **Agent 평가 과정**에서 평가 전에 각 Agent의 역할을 볼 수 있습니다. 평가가 끝나면 같은 패널에서 기준별 참고 근거, 점수·감점 이유, 개선 방향과 검수 결과를 펼쳐 볼 수 있습니다. 결과 화면의 **Agent별 결과 보기**를 누르면 해당 패널로 이동합니다.

점수는 연습용입니다. 수정 전 전사 원문은 평가 요청에 포함하지 않습니다.

결과 화면의 **평가 음성 듣기**를 누르면 서버가 검증된 총점과 감점 근거, 개선 방향으로 구성한 안내문을 Realtime이 읽습니다. **음성 안내 문장 보기**에서 내용을 확인할 수 있으며 재생 중에는 **재생 중지**가 표시됩니다. 이 재생은 기존 평가 결과를 사용하고 마이크 음성을 전송하지 않습니다.

## SQLite 연습 기록

SQLite는 별도 DB 서버 없이 파일에 데이터를 저장합니다. 이 프로젝트는 Python 기본 모듈 `sqlite3`를 사용하며, 연습 기록을 `data/answer_dataset.sqlite3`에 저장합니다. 파일이 없으면 첫 조회나 저장 때 만들어집니다. `record_source`가 `live`인 행은 프로그램에서 평가한 기록이고, `demo`인 행은 시연용 예시입니다.

1. 답변 평가를 누르면 FastAPI의 `POST /api/questions/{question_id}/evaluation`이 기존 RAG와 Agent 채점을 실행합니다.
2. 검증된 점수를 받으면 `practice.py`의 `save_practice()`가 `INSERT`로 제출한 최종 답변, 문항 ID, 기준 버전, 총점, 항목별 점수, 저장 시각을 기록합니다. SQL에서 `?`는 Python이 넘겨준 값을 넣는 자리입니다.
3. 같은 문항과 기준 버전에서 직전 실제 기록과 가장 최근 시연용 예시를 각각 `SELECT`로 찾습니다. 새 기록 저장과 비교 기준 조회는 한 트랜잭션으로 연결됩니다.
4. 결과 화면의 **이전 결과와 비교**에서 두 답변과 총점·항목별 차이를 볼 수 있습니다. 비교할 기록이 두 건이면 **비교 기준**에서 날짜와 점수로 고를 수 있습니다.

질문을 고른 뒤 오른쪽 **연습 기록**을 펼치면 기존 기록을 최근순으로 최대 50건 열어볼 수 있습니다. 날짜와 점수를 선택하면 제출한 답변과 채점 기준 버전을 확인할 수 있습니다.

[FastAPI의 문서 화면](http://127.0.0.1:8000/docs)에서 `GET /api/questions/{question_id}/history`를 펼치고 **Try it out**을 누릅니다. `question_id`에 `qa-003`처럼 연습한 문항 ID를 입력하면 최신 기록부터 조회됩니다. 해당 문항의 기록이 비어 있으면 `[]`가 표시됩니다. DB 파일은 프로젝트의 로컬 연습 기록을 보관하며 Git에서 제외합니다.

SQL로 직접 조회하려면 프로젝트 폴더의 CMD에서 다음 명령을 실행합니다.

```cmd
.venv\Scripts\python.exe -X utf8 -c "import sqlite3; db = sqlite3.connect('file:data/answer_dataset.sqlite3?mode=ro', uri=True); print(db.execute('SELECT id, question_id, total_score, rubric_version, record_source FROM practice_attempts ORDER BY created_at DESC, id DESC LIMIT 10').fetchall()); db.close()"
```

## STEP 1 개발 환경과 로컬 검색

아래 명령은 프로젝트 폴더의 Windows CMD에서 실행합니다. 호환 NVIDIA GPU와 드라이버가 있으면 CUDA 빌드를, CPU로 실행하려면 CPU 빌드를 선택합니다.

```cmd
REM RTX 4080 SUPER 및 호환 NVIDIA 드라이버에서 검증한 CUDA 13.0 빌드
.venv\Scripts\python.exe -m pip install torch==2.12.0+cu130 --index-url https://download.pytorch.org/whl/cu130
REM CPU만 사용하는 환경에서는 위 명령 대신 이 명령을 사용
.venv\Scripts\python.exe -m pip install torch==2.12.0 --index-url https://download.pytorch.org/whl/cpu
```

```cmd
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m pip check
.venv\Scripts\python.exe -c "import torch; print(torch.__version__, torch.version.cuda, torch.cuda.is_available())"
```

공유 API 키는 로컬 `.env`에 두고, Git에는 값이 비어 있는 `.env.example`만 포함합니다. 아래 DB 명령과 테스트는 OpenAI 호출 없이 실행됩니다.

### 저장 위치

| 위치 | 내용 |
| --- | --- |
| `data/answer_dataset.sqlite3` | 기존 연습 기록과 신규 기업 맞춤 면접 테이블입니다. 기존 고정 질문과 평가 기준은 기존 JSON에서 계속 읽습니다. |
| `data/answer_dataset.sqlite3.pre-step1-*.bak` | 기존 SQLite의 마이그레이션 직전 로컬 백업입니다. |
| `data/chroma_db/` | 운영용 ChromaDB 폴더입니다. 별도 서버 없이 로컬에 저장됩니다. |
| `data/step1_demo/demo.sqlite3`, `data/step1_demo/chroma_db/` | 가상 기업 두 곳의 문서 5개를 넣은 학습용 DB입니다. |

이미 생성한 SQLite 파일에 새 스키마를 적용할 때는 로컬 백업을 만든 다음 `.venv\Scripts\python.exe -B -X utf8 -m interview_foundation init`을 실행합니다. 이미 적용된 마이그레이션 버전은 다시 적용하지 않습니다. ChromaDB에는 기업 소개용 `company_documents`, 채용공고용 `job_posting_documents`, 기업과 무관한 공통 직무 지식용 `professional_knowledge` 컬렉션을 만듭니다.

### 가상 문서 등록과 검색

```cmd
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation demo
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation inspect --query "객체 YOLO" --company-id demo-a --job-posting-id demo-a-vision
.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```

첫 명령은 같은 ID로 다시 실행해도 학습 데이터를 중복 등록하지 않습니다. 두 번째 명령의 `collections`에서 문서·메타데이터·벡터 차원을 확인할 수 있습니다. 예시 조건에서 `keyword_results`와 `vector_results` 모두 `demo:a-vision:v1:0`을 반환합니다. 키워드 검색은 FTS5를 사용하고, 벡터 검색은 문서에 붙인 가상 벡터와 예시 질의 벡터를 비교합니다. 따라서 이 명령의 `--query`를 바꾸면 키워드 검색어만 달라집니다.

DB Browser for SQLite에서 학습용 `demo.sqlite3`를 연 뒤 **데이터 찾아보기**에서 `documents`, `document_versions`, `document_chunks`를 확인할 수 있습니다. **SQL 실행** 탭에서는 다음 쿼리를 실행할 수 있습니다.

```sql
SELECT c.chunk_id, d.company_id, d.job_posting_id, c.text
FROM document_chunks_fts
JOIN document_chunks AS c ON c.id = document_chunks_fts.rowid
JOIN documents AS d ON d.id = c.document_id
WHERE document_chunks_fts MATCH '"객체" AND "YOLO"'
  AND d.company_id = 'demo-a'
  AND d.job_posting_id = 'demo-a-vision';
```

- **SQLite의 테이블과 키**. 테이블은 같은 구조의 데이터 행을 모아 둔 곳입니다. `documents.id`는 문서를 유일하게 식별하는 기본 키입니다. `document_chunks`의 문서 ID와 버전은 `document_versions`를 가리키는 외래 키입니다.
- **ChromaDB의 컬렉션과 임베딩**. 컬렉션은 같은 용도의 벡터를 모아 둡니다. 원본 공고나 소개 페이지가 문서이고, 검색 대상으로 잘라 낸 일부가 Chunk입니다. Chunk의 벡터를 임베딩이라 부릅니다. 두 DB에서 같은 `chunk_id`를 사용합니다.
- **메타데이터와 검색 조건**. 벡터에 기업 ID, 공고 ID, 원문 URL, 수집 시각, 문서 버전, 직무 등의 설명을 붙입니다. Query는 검색 요청이고, Metadata Filtering은 기업 ID나 공고 ID로 검색 범위를 좁히는 기능입니다.
- **Persistence**. SQLite는 파일, ChromaDB는 폴더에 내용을 기록합니다. 프로그램을 종료한 뒤 다시 열어도 등록한 데이터를 읽을 수 있습니다.

운영 컬렉션은 외부에서 공급한 `text-embedding-3-small` 벡터와 1,536차원 설정을 사용합니다. 다른 모델이나 차원을 쓰려면 새 컬렉션 저장 경로에 같은 원문 Chunk를 다시 임베딩해 색인합니다. 현재 운영 컬렉션은 비어 있습니다. FTS5의 `unicode61`은 단어를 기준으로 검색하며, 한국어 조사·복합어 때문에 어절 내부의 단어를 놓칠 수 있습니다. 형태소나 부분 일치 검색의 개선 여부는 실제 공고를 사용한 후속 단계에서 확인합니다.

## STEP 2 채용공고 수집과 전처리

Windows CMD에서 프로젝트 폴더로 이동해 실행합니다. 운영 SQLite의 마이그레이션은 적용되어 있습니다. 학습할 때는 아래처럼 별도 DB에서 가상 공고를 저장할 수 있습니다.

```cmd
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation migrate --db data/step2_demo/postings.sqlite3 --create
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation collect-text --file tests/fixtures/job_posting.txt --db data/step2_demo/postings.sqlite3
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation list-postings --db data/step2_demo/postings.sqlite3
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation show-posting 수집기록ID --include-content --db data/step2_demo/postings.sqlite3
```

마지막 명령의 `수집기록ID`에는 조회 결과의 `id`를 넣습니다. 문서 ID와 공고 ID는 별도로 표시됩니다. `--include-content`를 넣으면 버전에 저장된 원문 HTML 또는 텍스트, 추출 본문, 전처리 결과를 확인할 수 있습니다. 동일 공고에 공백 같은 표현만 달라졌다면 이전 버전을 재사용합니다. URL 없이 저장한 공고의 변경본은 `collect-text`에 `--posting-id 기존공고ID`를 추가해 기존 문서에 연결합니다. URL이 있는 문서는 `--source-url`에 원래 입력한 주소를 넣어 직접 입력으로 이어갈 수 있습니다.

- `collect-text --text "공고 내용"`로 직접 입력할 수 있습니다. 여러 줄을 붙여넣을 때는 `--stdin`을 쓰고 Windows CMD에서 `Ctrl+Z`를 누른 뒤 Enter를 누르거나, TXT로 저장해 `--file`을 사용합니다. `--company`, `--title`, `--category`는 사용자가 확인한 정보가 본문에 부족할 때 사용할 수 있습니다.
- `collect-url "공개 채용공고 URL"`은 주소를 검증하고 공개 채용공고 한 건을 요청합니다. `robots.txt` 정책과 중간 이동 주소를 확인합니다. 접근이 제한되거나 페이지가 JavaScript에서만 그려지는 경우, 사용자가 제공할 수 있는 텍스트를 직접 입력할 수 있습니다. `collect-text --source-url`은 출처를 기록하며 해당 주소에 요청하지 않습니다.
- `--db`를 생략하면 운영 파일인 `data/answer_dataset.sqlite3`에 기록합니다. 테스트와 학습은 `data/step2_demo/`에서 진행합니다.

| 상태 | 의미 |
| --- | --- |
| `collected / format_validated` | 프로그램 검증을 통과해 문서 버전이 등록됐습니다. 공식 출처와 의미 품질의 검수는 대기 상태입니다. |
| `collected / needs_review` | 기업명·직무·본문 등 확인이 필요한 정보가 있습니다. 추출 결과를 수집 기록에서 확인할 수 있습니다. |
| `failed / not_validated` | URL, 정책, 응답, 입력 또는 저장 문제로 완료하지 못했습니다. 사유는 `detail_code`에 표시됩니다. |
| `index_status: pending` | SQLite에 문서가 등록됐고, Chunk·임베딩·벡터 색인은 준비 중입니다. |

웹 **크롤링**은 페이지나 링크를 탐색해 수집 대상을 찾는 작업이고, **스크래핑**은 특정 페이지에서 필요한 내용을 뽑는 작업입니다. 여기서는 입력한 페이지와 수집 정책만 확인한 뒤 공고를 추출합니다. HTML에서는 Schema.org의 `JobPosting` 데이터, 주요 본문 영역, 일반 본문 순서로 확인합니다. 원본과 전처리 결과를 함께 보관하고, 기업명·자격요건 등을 이름 있는 항목으로 정리한 JSON을 구조화 데이터로 저장합니다. 전처리 본문과 구조화 필드를 SHA-256 **Content Hash**로 비교해 변경됐을 때만 새 문서 버전을 만듭니다. 향후 이 버전에서 Chunk를 만들어 SQLite FTS5와 ChromaDB에 같은 Chunk ID로 연결할 수 있습니다.

DB Browser for SQLite에서 `data/step2_demo/postings.sqlite3`를 연 뒤 **SQL 실행**에 다음 예시를 입력하면 수집 시도와 버전을 비교할 수 있습니다.

```sql
SELECT a.id, a.collection_status, a.validation_status, a.detail_code,
       a.document_id, a.document_version, a.reused_version,
       NULLIF(v.source_url, '') AS source_url, v.content_hash, v.processed_text,
       v.index_status
FROM posting_collections AS a
LEFT JOIN document_versions AS v
  ON v.document_id = a.document_id AND v.version = a.document_version
ORDER BY a.collected_at DESC;
```

## STEP 3 문서 분할과 RAG 검색

Windows CMD에서 프로젝트 루트로 이동해 공개 cl100k_base 어휘를 준비합니다. 어휘 파일은 .cache/tiktoken에 저장되며 문서 분할과 전체 자동 테스트에서 사용합니다. 최초 다운로드에는 인터넷 연결이 필요합니다.

```cmd
set "TIKTOKEN_CACHE_DIR=%CD%\.cache\tiktoken"
.venv\Scripts\python.exe -B -X utf8 -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"
.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```

실제 BGE 재순위를 실행할 때만 아래 모델 파일을 다운로드합니다. 자동 테스트는 모델 다운로드 없이 실행할 수 있습니다.

```cmd
set "HF_HUB_DISABLE_TELEMETRY=1"
set "HF_HUB_DISABLE_IMPLICIT_TOKEN=1"
.venv\Scripts\python.exe -B -X utf8 -c "from huggingface_hub import snapshot_download; snapshot_download('BAAI/bge-reranker-v2-m3', revision='953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e', token=False, local_dir='models/bge-reranker-v2-m3/953dc6f', allow_patterns=['config.json','model.safetensors','sentencepiece.bpe.model','special_tokens_map.json','tokenizer.json','tokenizer_config.json'])"
```

토크나이저 어휘는 공개 파일이고 BGE는 로컬에서 추론합니다. 검색 명령은 기본값에서 OpenAI API를 호출하지 않습니다. BGE는 로컬 Safetensors를 사용하며 원격 모델 코드를 실행하지 않습니다.

### 저장 위치와 실행 예시

운영 SQLite `data/answer_dataset.sqlite3`에는 버전 3의 스키마를 적용했습니다. 실습용 SQLite는 `data/step3_demo/postings.sqlite3`, 실습용 ChromaDB는 `data/step3_demo/chroma_db/` 아래에 있습니다. 운영 벡터를 사용할 때는 `data/chroma_db/` 아래의 별도 색인 프로필에 기록합니다. STEP 1에서 만든 컬렉션에는 변경을 적용하지 않습니다.

```cmd
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation rag-demo
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation rag-chunks document-73302ba50e40b96e07585aeb --version 1 --include-content
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation rag-search "TensorRT 배포 지연 조건을 어떻게 검증하나요?" --company-id company-6b27a3a91931e03b4a5a6b43 --posting-id job-73302ba50e40b96e07585aeb --document-id document-73302ba50e40b96e07585aeb --version 1 --include-company --professional-role "컴퓨터 비전"
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation rag-benchmark --device cuda
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation rag-benchmark --device cpu
```

`rag-demo`는 기존 STEP 2 실습 DB가 있으면 복사하고, 가상 비전 공고와 두 번째 기업의 공고·공통 직무 자료를 추가합니다. 소스 DB를 보존하고 재실행해도 같은 문서와 Chunk를 중복 등록하지 않습니다. 안내된 가상 공고의 버전 1에는 Chunk 15개가 있고, 첫 세 Chunk의 입력은 **383, 384, 383토큰**, 중첩은 **0, 79, 80토큰**입니다. `rag-chunks`의 `document`에서 원본과 전처리 문서, `chunks`에서 정확한 분할 위치·토큰 수·중첩, `vectors`에서 1,536차원과 ChromaDB 메타데이터를 확인할 수 있습니다. 출력만 보려는 경우 `--include-content`를 생략할 수 있습니다.

`rag-search`에서 `keyword.ranking`, `vector.ranking`, `rrf_ranking`, `candidates`, `final`을 순서대로 보면 같은 질의가 단계마다 어떻게 바뀌는지 확인할 수 있습니다. 예시 질의의 한 Chunk가 RRF 6위에서 BGE 1위로 이동했습니다. `--keyword-only`로 벡터 검색을 끄고, `--skip-reranker`로 RRF 순위 그대로 확인할 수 있습니다. BGE는 기본적으로 CUDA를 우선 사용하며 CUDA가 없으면 CPU를 사용합니다. 질의는 `--additional-query`로 최대 두 개를 명시적으로 추가할 수 있습니다.

- **Chunking**은 전처리 문서를 문장·단락 경계 중심으로 잘라 원문 위치와 함께 저장하는 과정입니다. 문맥용 제목과 섹션을 더한 입력까지 최대 400토큰이며, 경계에서 최대 80토큰을 겹칩니다.
- **Embedding과 Vector Search**는 질의와 Chunk를 벡터로 표현해 가까운 순으로 검색합니다. 코사인 **거리**는 작을수록 가깝습니다. 실습 벡터 `test-lexical-hash-v1`은 정규화한 단어의 해시를 좌표로 사용하고, 운영 프로필에는 `text-embedding-3-small`을 설정했습니다.
- **FTS5와 BM25**는 검색용 텍스트의 단어를 색인하고 일치하는 Chunk를 정렬합니다. SQLite의 BM25는 값이 작을수록 상위입니다. 보조 색인에서 `YOLO로`, `객체를`, `영상 처리`의 일부 표현을 정규화하고, `C++`, `C#`, `.NET`은 각기 다른 검색용 별칭으로 처리합니다. 원문 표기와 기존 FTS5는 보존합니다.
- **Hybrid Search와 RRF**는 후보 ID를 합치고 각 검색의 순위에 `1 / (60 + 순위)`를 적용해 더합니다. 두 검색은 각 최대 10개, BGE 입력은 최대 10개, 최종 표시는 최대 5개입니다. 기업·공고·문서 버전을 코드에서 제한합니다. 공통 직무 자료는 지정한 직무만 포함합니다.
- **Reranking**은 질의와 각 후보 입력을 쌍으로 보고 관련성을 다시 평가합니다. BGE 점수는 순위에 사용하는 모델 출력입니다. 결과에는 쌍의 토큰 수, 잘림 표시, 사용 장치, 모델 및 잠정 순위가 포함됩니다.

SQLite의 `rag_index_state`에서 키워드와 벡터 색인 상태를 따로 확인할 수 있습니다. 벡터 쓰기에 실패하면 키워드 색인을 유지하고, 재실행 시 이미 저장한 벡터와 같은 Chunk의 임베딩 캐시를 재사용합니다. 벡터 검색이나 BGE가 실패하면 각각 부분 결과 또는 RRF 대체 상태를 표시합니다.

### 검증 결과와 실제 API 활성화

STEP 3에서는 가상 임베딩을 사용한 검색 경로와 로컬 BGE 재순위를 검증했습니다. 실제 OpenAI 임베딩 호출과 운영 검색 성능은 아직 검증하지 않았습니다. 채용공고 기반 신규 Agent와 평가 시스템은 후속 단계의 개발 범위입니다.

사전에 정답 구절을 정한 가상 질의 3개에서 Hit Rate@5는 모두 1.00이었습니다. Recall@5는 BM25 **0.750**, 가상 벡터 **1.000**, RRF **0.917**, BGE **1.000**이었고, MRR@5는 **0.400, 0.667, 0.833, 1.000**이었습니다. 실제 BGE를 사용했으며 후보 생성에 사용한 벡터가 가상이므로 운영 임베딩의 의미 검색 성능은 별도로 검증해야 합니다.

이 컴퓨터에서 후보 5개와 10개의 로딩 후 추론은 RTX 4080 SUPER에서 약 40ms와 72ms, CPU 4스레드에서 약 1.43초와 2.80초였습니다. 실제 출력은 `data/step3_demo/benchmark_cuda.json`과 `benchmark_cpu.json`에 저장했습니다. CPU·GPU 측정 결과는 이 입력 길이와 환경을 기준으로 합니다.

공유 키의 보안 상태를 확인하고 사용자 승인을 받은 뒤, 형식 검증을 마친 운영 문서로만 아래 방식의 실제 임베딩 시험을 실행할 수 있습니다. `문서ID` 등은 운영 DB의 값으로 바꿉니다. 두 명령 모두 `--enable-openai`가 있을 때만 OpenAI 요청을 허용합니다.

```cmd
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation rag-index 문서ID --version 1 --db data/answer_dataset.sqlite3 --production --enable-openai
.venv\Scripts\python.exe -B -X utf8 -m interview_foundation rag-search "검색 질의" --company-id 기업ID --posting-id 공고ID --document-id 문서ID --version 1 --db data/answer_dataset.sqlite3 --production --enable-openai
```

### 개발 단계 공통 보고 규칙

개발 단계 완료 시 일반 사용자 답변 뒤에 ChatGPT에 복사할 독립적인 한국어 보고서를 하나의 Markdown 코드 블록으로 제공합니다. 항목은 A 작업 단계 및 완료 여부, B 작업 요약, C 변경 및 신규 생성 파일, D 기능과 데이터 흐름, E 데이터·실행 예시, F 실제 테스트 결과, G 기존 기능 유지 여부, H 문제와 해결, I 학습 가이드, J 보안 및 Git 상태, K 미구현·미검증 사항, L 다음 단계 추천, M ChatGPT 검토 요청입니다. 실제 실행 결과와 추정을 표시하고, 요청받은 단계에서 작업을 마칩니다.

M 항목에는 아래 문장을 사용합니다.

> 위 Codex 개발 결과를 검토하고, 구현 상태와 문제점, 개선 필요 사항을 설명해줘. 다음 단계로 진행할 수 있는지 판단하고, 진행 가능하다면 기존 확정 설계와 이번 개발 결과를 반영한 다음 단계 Codex 프롬프트를 복사 가능한 형태로 작성해줘.
