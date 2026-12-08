from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    JsonValue,
    StringConstraints,
    model_validator,
)

from rag import Rubric


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
SourceType = Literal["company", "job_posting", "professional"]
WorkStatus = Literal["pending", "running", "succeeded", "failed", "needs_rework"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompanyRef(Contract):
    id: Text
    name: Text


class JobPostingRef(Contract):
    id: Text
    company_id: Text
    title: Text
    url: HttpUrl | None = None


class DocumentRef(Contract):
    id: Text
    version: Annotated[int, Field(strict=True, ge=1)]
    source_type: SourceType
    source_url: HttpUrl | None = None
    collected_at: AwareDatetime
    title: Text
    company_id: Text | None = None
    job_posting_id: Text | None = None
    job_category: Text | None = None
    technology: Text | None = None

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        scope = (self.company_id is not None, self.job_posting_id is not None)
        scopes = {"company": (True, False), "job_posting": (True, True), "professional": (False, False)}
        if scope != scopes[self.source_type]:
            raise ValueError("Company and posting IDs must match the document source type.")
        return self


class PostingFields(Contract):
    company_name: Text | None = None
    posting_title: Text | None = None
    job_title: Text | None = None
    job_category: Text | None = None
    responsibilities: list[Text] = Field(default_factory=list)
    required_qualifications: list[Text] = Field(default_factory=list)
    preferred_qualifications: list[Text] = Field(default_factory=list)
    required_skills: list[Text] = Field(default_factory=list)
    work_arrangement: list[Text] = Field(default_factory=list)
    experience_requirements: list[Text] = Field(default_factory=list)


class CollectedPosting(Contract):
    fields: PostingFields
    raw_format: Literal["html", "text"]
    raw_text: str
    extracted_text: str
    processed_text: Text
    source_kind: Literal["public_posting", "user_input"]
    source_url: Text | None = None
    collected_at: AwareDatetime
    issues: list[Text] = Field(default_factory=list)


class DocumentChunk(Contract):
    id: Text
    document: DocumentRef
    position: Annotated[int, Field(strict=True, ge=0)]
    text: Text


class GeneratedQuestion(Contract):
    id: Annotated[str, StringConstraints(pattern=r"^generated:\S+$")]
    position: Annotated[int, Field(strict=True, ge=1, le=5)]
    prompt: Text
    rubric: Rubric
    evidence_chunk_ids: list[Text] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_rubric_reference(self) -> Self:
        if self.id != self.rubric.question_id or not self.rubric.version.strip():
            raise ValueError("The rubric needs a version and must reference this question.")
        return self


class SessionRef(Contract):
    id: Text
    question_set_id: Text
    status: Literal["prepared", "in_progress", "completed", "cancelled"]


class WorkIssue(Contract):
    code: Text
    detail: Text
    retryable: bool


class AgentWork(Contract):
    agent: Literal["A", "B", "C", "D", "E", "F", "Supervisor"]
    stage: Text
    status: WorkStatus
    attempt: Annotated[int, Field(strict=True, ge=1)] = 1
    issue: WorkIssue | None = None
    output: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def validate_issue(self) -> Self:
        if self.status in {"failed", "needs_rework"} and self.issue is None:
            raise ValueError("Failed work or requested rework must describe the issue.")
        return self


class SharedState(Contract):
    company: CompanyRef
    posting: JobPostingRef
    documents: list[DocumentRef] = Field(default_factory=list)
    chunks: list[DocumentChunk] = Field(default_factory=list)
    questions: list[GeneratedQuestion] = Field(default_factory=list, max_length=5)
    session: SessionRef | None = None
    work: list[AgentWork] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        if self.posting.company_id != self.company.id:
            raise ValueError("The posting must belong to the selected company.")
        for document in [*self.documents, *(chunk.document for chunk in self.chunks)]:
            if document.company_id not in (None, self.company.id):
                raise ValueError("A document belongs to a different company.")
            if document.job_posting_id not in (None, self.posting.id):
                raise ValueError("A document belongs to a different job posting.")
        if len({item.id for item in self.questions}) != len(self.questions):
            raise ValueError("Question IDs must be unique.")
        if len({item.position for item in self.questions}) != len(self.questions):
            raise ValueError("Question positions must be unique.")
        return self
