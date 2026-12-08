CREATE TABLE companies (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL
);

CREATE TABLE job_postings (
    id TEXT PRIMARY KEY NOT NULL,
    company_id TEXT NOT NULL REFERENCES companies(id),
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    UNIQUE (company_id, url),
    UNIQUE (id, company_id)
);

CREATE TABLE documents (
    id TEXT PRIMARY KEY NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN ('company', 'job_posting', 'professional')),
    company_id TEXT REFERENCES companies(id),
    job_posting_id TEXT,
    job_category TEXT,
    technology TEXT,
    FOREIGN KEY (job_posting_id, company_id) REFERENCES job_postings(id, company_id),
    CHECK (
        (source_type = 'company' AND company_id IS NOT NULL AND job_posting_id IS NULL)
        OR (source_type = 'job_posting' AND company_id IS NOT NULL AND job_posting_id IS NOT NULL)
        OR (source_type = 'professional' AND company_id IS NULL AND job_posting_id IS NULL)
    )
);

CREATE TABLE document_versions (
    document_id TEXT NOT NULL REFERENCES documents(id),
    version INTEGER NOT NULL CHECK (version >= 1),
    source_url TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    title TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    PRIMARY KEY (document_id, version)
);

CREATE TABLE document_chunks (
    id INTEGER PRIMARY KEY,
    chunk_id TEXT NOT NULL UNIQUE,
    document_id TEXT NOT NULL,
    document_version INTEGER NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    text TEXT NOT NULL,
    FOREIGN KEY (document_id, document_version) REFERENCES document_versions(document_id, version),
    UNIQUE (document_id, document_version, position)
);

CREATE VIRTUAL TABLE document_chunks_fts USING fts5(
    text, content='document_chunks', content_rowid='id', tokenize='unicode61'
);

CREATE TRIGGER document_chunks_ai AFTER INSERT ON document_chunks BEGIN
    INSERT INTO document_chunks_fts(rowid, text) VALUES (new.id, new.text);
END;

CREATE TRIGGER document_chunks_ad AFTER DELETE ON document_chunks BEGIN
    INSERT INTO document_chunks_fts(document_chunks_fts, rowid, text)
    VALUES ('delete', old.id, old.text);
END;

CREATE TRIGGER document_chunks_au AFTER UPDATE ON document_chunks BEGIN
    INSERT INTO document_chunks_fts(document_chunks_fts, rowid, text)
    VALUES ('delete', old.id, old.text);
    INSERT INTO document_chunks_fts(rowid, text) VALUES (new.id, new.text);
END;

CREATE TABLE posting_analyses (
    id TEXT PRIMARY KEY NOT NULL,
    job_posting_id TEXT NOT NULL REFERENCES job_postings(id),
    document_id TEXT NOT NULL,
    document_version INTEGER NOT NULL,
    analysis_json TEXT NOT NULL CHECK (json_valid(analysis_json)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (document_id, document_version) REFERENCES document_versions(document_id, version)
);

CREATE TABLE question_sets (
    id TEXT PRIMARY KEY NOT NULL,
    analysis_id TEXT NOT NULL REFERENCES posting_analyses(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE interview_questions (
    id TEXT PRIMARY KEY NOT NULL CHECK (substr(id, 1, 10) = 'generated:' AND length(id) > 10),
    question_set_id TEXT NOT NULL REFERENCES question_sets(id),
    position INTEGER NOT NULL CHECK (position BETWEEN 1 AND 5),
    prompt TEXT NOT NULL,
    evidence_chunk_ids_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(evidence_chunk_ids_json)),
    UNIQUE (question_set_id, position),
    UNIQUE (id, question_set_id)
);

CREATE TABLE question_rubrics (
    question_id TEXT NOT NULL REFERENCES interview_questions(id),
    version TEXT NOT NULL,
    criteria_json TEXT NOT NULL CHECK (json_valid(criteria_json)),
    PRIMARY KEY (question_id, version)
);

CREATE TABLE interview_sessions (
    id TEXT PRIMARY KEY NOT NULL,
    question_set_id TEXT NOT NULL REFERENCES question_sets(id),
    status TEXT NOT NULL CHECK (status IN ('prepared', 'in_progress', 'completed', 'cancelled')),
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ended_at TEXT,
    UNIQUE (id, question_set_id)
);

CREATE TABLE interview_answers (
    id TEXT PRIMARY KEY NOT NULL,
    session_id TEXT NOT NULL,
    question_set_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    stt_original TEXT,
    final_answer TEXT NOT NULL,
    submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (session_id, question_set_id) REFERENCES interview_sessions(id, question_set_id),
    FOREIGN KEY (question_id, question_set_id) REFERENCES interview_questions(id, question_set_id),
    UNIQUE (id, question_id)
);

CREATE TABLE answer_evaluations (
    id TEXT PRIMARY KEY NOT NULL,
    answer_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    rubric_version TEXT NOT NULL,
    total_score INTEGER NOT NULL CHECK (total_score BETWEEN 0 AND 100),
    scores_json TEXT NOT NULL CHECK (json_valid(scores_json)),
    feedback_json TEXT CHECK (json_valid(feedback_json)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (answer_id, question_id) REFERENCES interview_answers(id, question_id),
    FOREIGN KEY (question_id, rubric_version) REFERENCES question_rubrics(question_id, version)
);

CREATE TABLE agent_runs (
    id TEXT PRIMARY KEY NOT NULL,
    job_posting_id TEXT NOT NULL REFERENCES job_postings(id),
    session_id TEXT REFERENCES interview_sessions(id),
    agent TEXT NOT NULL CHECK (agent IN ('A', 'B', 'C', 'D', 'E', 'F', 'Supervisor')),
    stage TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'needs_rework')),
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    output_json TEXT CHECK (json_valid(output_json)),
    issue_json TEXT CHECK (json_valid(issue_json)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE supervisor_reviews (
    id TEXT PRIMARY KEY NOT NULL,
    review_run_id TEXT NOT NULL REFERENCES agent_runs(id),
    reviewed_run_id TEXT NOT NULL REFERENCES agent_runs(id),
    decision TEXT NOT NULL CHECK (decision IN ('approved', 'rework', 'rejected')),
    reason TEXT NOT NULL,
    CHECK (review_run_id <> reviewed_run_id)
);

CREATE TABLE rag_searches (
    id TEXT PRIMARY KEY NOT NULL,
    agent_run_id TEXT NOT NULL REFERENCES agent_runs(id),
    query TEXT NOT NULL,
    filters_json TEXT NOT NULL CHECK (json_valid(filters_json)),
    results_json TEXT NOT NULL CHECK (json_valid(results_json)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX documents_scope ON documents(company_id, job_posting_id);
CREATE INDEX interview_answers_session ON interview_answers(session_id, question_id);
CREATE INDEX agent_runs_posting ON agent_runs(job_posting_id, created_at);
