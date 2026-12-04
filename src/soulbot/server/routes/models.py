"""HTTP request models shared by the API route modules."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

MAX_API_NAME_CHARS = 128
MAX_API_ID_CHARS = 256
MAX_API_PATH_CHARS = 1024
MAX_API_TITLE_CHARS = 500
MAX_API_REPO_CHARS = 256


class RunAgentRequest(BaseModel):
    app_name: str = Field(min_length=1, max_length=MAX_API_NAME_CHARS)
    user_id: str = Field(min_length=1, max_length=MAX_API_ID_CHARS)
    session_id: str = Field(min_length=1, max_length=MAX_API_ID_CHARS)
    new_message: Optional[dict] = None
    streaming: bool = False


class CreateSessionRequest(BaseModel):
    session_id: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=MAX_API_ID_CHARS,
    )
    state: Optional[dict] = None
    title: Optional[str] = Field(default=None, max_length=MAX_API_TITLE_CHARS)


class CreateAgentRequest(BaseModel):
    name: str = Field(max_length=56)
    template: str = Field(default="basic", min_length=1, max_length=MAX_API_NAME_CHARS)


class DeleteAisopRequest(BaseModel):
    path: str = Field(min_length=1, max_length=MAX_API_PATH_CHARS)


class AddFromLibraryRequest(BaseModel):
    group: str = Field(min_length=1, max_length=MAX_API_NAME_CHARS)


class AddAispFromLibraryRequest(BaseModel):
    skill: str = Field(min_length=1, max_length=MAX_API_NAME_CHARS)


class EnvUpdateRequest(BaseModel):
    content: str  # Agent route bounds the projection and the merged UTF-8 separately.


class DownloadFromStoreRequest(BaseModel):
    program: str = Field(min_length=1, max_length=MAX_API_NAME_CHARS)
    repo: str = Field(default="", max_length=MAX_API_REPO_CHARS)
    overwrite: bool = False


class InstallFromStoreRequest(BaseModel):
    program: str = Field(min_length=1, max_length=MAX_API_NAME_CHARS)
    agent_name: str = Field(min_length=1, max_length=56)
    repo: str = Field(default="", max_length=MAX_API_REPO_CHARS)
    overwrite: bool = False


class DownloadAispRequest(BaseModel):
    skill: str = Field(min_length=1, max_length=MAX_API_NAME_CHARS)
    repo: str = Field(default="", max_length=MAX_API_REPO_CHARS)
    overwrite: bool = False


class InstallAispRequest(BaseModel):
    skill: str = Field(min_length=1, max_length=MAX_API_NAME_CHARS)
    agent_name: str = Field(min_length=1, max_length=56)
    repo: str = Field(default="", max_length=MAX_API_REPO_CHARS)
    overwrite: bool = False


class AddRepoRequest(BaseModel):
    repo: str = Field(min_length=1, max_length=MAX_API_REPO_CHARS)


class RemoveRepoRequest(BaseModel):
    repo: str = Field(min_length=1, max_length=MAX_API_REPO_CHARS)


__all__ = [
    "AddAispFromLibraryRequest",
    "AddFromLibraryRequest",
    "AddRepoRequest",
    "CreateAgentRequest",
    "CreateSessionRequest",
    "DeleteAisopRequest",
    "DownloadAispRequest",
    "DownloadFromStoreRequest",
    "EnvUpdateRequest",
    "InstallAispRequest",
    "InstallFromStoreRequest",
    "RemoveRepoRequest",
    "RunAgentRequest",
]
