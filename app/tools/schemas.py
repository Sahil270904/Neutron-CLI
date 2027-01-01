"""Strict Pydantic schemas for all tool arguments.

Malformed or hallucinated arguments are rejected here (or by the tool
executor) and turned into an error ToolMessage instead of crashing.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator


class LookupContactArgs(BaseModel):
    name: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Full or partial name of the person to look up (e.g. 'Rahul').",
    )
    relationship: str | None = Field(
        default=None,
        max_length=100,
        description="Optional relationship filter, e.g. 'friend', 'colleague', 'family'.",
    )


class RagSearchArgs(BaseModel):
    query: str = Field(
        ...,
        min_length=2,
        max_length=1000,
        description="What to search for in the user's personal knowledge base.",
    )
    top_k: int | None = Field(
        default=None,
        ge=1,
        le=10,
        description="Number of passages to return (defaults to the configured RAG_TOP_K).",
    )


class SearchMemoryArgs(BaseModel):
    query: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description=(
            "What to look for among saved memories (e.g. 'drink preference', 'email tone'). "
            "Describe the topic/fact being remembered, updated, or forgotten."
        ),
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of saved memories to return (default 5).",
    )


class SaveMemoryArgs(BaseModel):
    fact: str = Field(
        ...,
        min_length=3,
        max_length=2000,
        description=(
            "A single durable fact or preference about the user to remember across "
            "sessions (e.g. 'The user prefers concise emails with no emojis')."
        ),
    )
    category: str = Field(
        default="general",
        max_length=50,
        description="Short category label: preference, personal, project, contact, general.",
    )


class UpdateMemoryArgs(BaseModel):
    memory_id: int = Field(
        ...,
        ge=1,
        description="The id of the saved memory to overwrite, taken from search_memory results.",
    )
    new_content: str = Field(
        ...,
        min_length=3,
        max_length=2000,
        description="The complete new text for the memory (replaces the old content).",
    )
    category: str | None = Field(
        default=None,
        max_length=50,
        description="Optional new category label; omit to keep the existing category.",
    )

    @field_validator("category", mode="before")
    @classmethod
    def _blank_category_to_none(cls, value: object) -> object:
        return value or None


class DeleteMemoryArgs(BaseModel):
    fact: str | None = Field(
        default=None,
        min_length=2,
        max_length=500,
        description=(
            "A distinctive key phrase from the saved fact (e.g. 'tea preference') or the "
            "exact fact text, identifying which remembered fact to delete."
        ),
    )
    memory_id: int | None = Field(
        default=None,
        ge=1,
        description=(
            "The id of the saved memory to delete, taken from search_memory results. "
            "Preferred over `fact` when the id is known."
        ),
    )

    @model_validator(mode="after")
    def _require_identifier(self) -> "DeleteMemoryArgs":
        if self.memory_id is None and not (self.fact and self.fact.strip()):
            raise ValueError("Provide either memory_id (preferred) or a key phrase in fact.")
        return self


class SearchConversationsArgs(BaseModel):
    query: str = Field(
        default="",
        max_length=500,
        description=(
            "Keywords or a phrase to look for in saved desktop conversations "
            "(titles and messages), e.g. 'Orion launch date' or 'wifi password'. "
            "Leave empty to list the most recent saved conversations."
        ),
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of matching conversations/snippets to return (default 5).",
    )


class ReadConversationArgs(BaseModel):
    chat_id: str | None = Field(
        default=None,
        max_length=100,
        description=(
            "Saved conversation id from search_conversations (e.g. 'desktop-1a2b3c4d5e6f'). "
            "Preferred when known."
        ),
    )
    title: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "Title of the saved conversation to read (exact or partial, case-insensitive). "
            "Use when you do not have the chat_id. Omit both chat_id and title to read the "
            "most recently updated non-empty conversation."
        ),
    )
    max_chars: int = Field(
        default=12000,
        ge=100,
        le=100000,
        description="Maximum number of transcript characters to return (default 12000).",
    )

    @field_validator("chat_id", "title", mode="before")
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class ListDirArgs(BaseModel):
    path: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description=(
            "Any folder path on the user's machine (e.g. 'C:\\Users\\sahil\\Projects' or "
            "'D:\\Work'). Absolute paths are preferred."
        ),
    )


class ReadTextFileArgs(BaseModel):
    path: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Any UTF-8 text file path on the user's machine.",
    )
    max_chars: int = Field(
        default=8000,
        ge=1,
        le=200_000,
        description="Maximum number of characters to return (default 8000).",
    )


class CreateFolderArgs(BaseModel):
    folder_path: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Path of the folder to create (parent folders are created if needed).",
    )


class WriteTextFileArgs(BaseModel):
    file_path: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Path of the text file to create or overwrite.",
    )
    content: str = Field(
        ...,
        max_length=500_000,
        description="Full UTF-8 text content to write to the file.",
    )
    overwrite: bool = Field(
        default=False,
        description="Must be true to replace an existing file. Leave false for new files.",
    )


class MoveOrRenameArgs(BaseModel):
    src_path: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Existing file or folder to move/rename.",
    )
    dst_path: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Destination path (must not already exist).",
    )


class DeletePathArgs(BaseModel):
    target_path: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="File or folder to permanently delete. Folders are deleted recursively.",
    )


class SendEmailArgs(BaseModel):
    to: EmailStr = Field(
        ...,
        description=(
            "Recipient email address. Must come from lookup_contact or be explicitly "
            "provided by the user — never invented."
        ),
    )
    subject: str = Field(..., min_length=1, max_length=300, description="Email subject line.")
    body: str = Field(..., min_length=1, max_length=20000, description="Plain-text email body.")
    cc: EmailStr | None = Field(
        default=None,
        description="Optional CC email address. Omit if not needed.",
    )

    @field_validator("cc", mode="before")
    @classmethod
    def _blank_cc_to_none(cls, value: object) -> object:
        # Models often send "" for optional fields; treat it as "no CC".
        return value or None


# --------------------------------------------------------------------------- #
# Web browsing
# --------------------------------------------------------------------------- #
class WebFetchArgs(BaseModel):
    url: str = Field(
        ...,
        min_length=4,
        max_length=2000,
        description="Absolute http:// or https:// URL to fetch.",
    )
    extract_links: bool = Field(
        default=False,
        description="When true, include a deduplicated list of hyperlinks found in the main content.",
    )
    max_chars: int | None = Field(
        default=None,
        ge=200,
        le=200_000,
        description="Maximum characters of Markdown to return before truncating (default 15000).",
    )


# --------------------------------------------------------------------------- #
# Browser control (Playwright)
# --------------------------------------------------------------------------- #
class BrowserNavigateArgs(BaseModel):
    url: str = Field(
        ...,
        min_length=4,
        max_length=2000,
        description="Absolute http:// or https:// URL to open in the browser.",
    )
    wait_until: Literal["domcontentloaded", "networkidle"] = Field(
        default="domcontentloaded",
        description="Load state to wait for: 'domcontentloaded' (fast) or 'networkidle' (all requests settled).",
    )


class BrowserGetDomArgs(BaseModel):
    max_elements: int = Field(
        default=100,
        ge=1,
        le=500,
        description="Maximum number of interactive elements to include in the snapshot (default 100).",
    )


class BrowserClickArgs(BaseModel):
    target: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description=(
            "What to click: an element ref from browser_get_dom (e.g. 'n3'), "
            "a CSS selector, or the visible text of a button/link."
        ),
    )


class BrowserTypeArgs(BaseModel):
    target: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Input element ref (e.g. 'n2'), CSS selector, or visible label of the input.",
    )
    text: str = Field(
        ...,
        max_length=10_000,
        description="Text to type into the element.",
    )
    clear_first: bool = Field(
        default=True,
        description="Clear any existing value in the field before typing (default true).",
    )
    submit: bool = Field(
        default=False,
        description="Press Enter after typing to submit the field/form (default false).",
    )


class BrowserScrollArgs(BaseModel):
    direction: Literal["up", "down", "top", "bottom"] = Field(
        ...,
        description="Scroll direction: 'up', 'down', 'top', or 'bottom'.",
    )
    amount: int = Field(
        default=500,
        ge=1,
        le=100_000,
        description="Pixels to scroll for 'up'/'down' (default 500; ignored for 'top'/'bottom').",
    )


class BrowserScreenshotArgs(BaseModel):
    full_page: bool = Field(
        default=False,
        description="Capture the entire scrollable page instead of just the visible viewport (default false).",
    )
    path: str | None = Field(
        default=None,
        max_length=1000,
        description="Optional file path where the PNG should be saved (e.g. 'D:\\Work\\shot.png').",
    )


class BrowserCloseArgs(BaseModel):
    """browser_close takes no arguments."""


# --------------------------------------------------------------------------- #
# Code execution
# --------------------------------------------------------------------------- #
class RunCodeArgs(BaseModel):
    language: Literal["python", "javascript", "bash"] = Field(
        ...,
        description="Runtime language to execute: 'python', 'javascript', or 'bash'.",
    )
    code: str = Field(
        ...,
        min_length=1,
        max_length=100_000,
        description="Source code snippet to run.",
    )
    timeout: int | None = Field(
        default=None,
        ge=1,
        description="Max execution time in seconds (default 30; hard-capped by CODE_EXEC_MAX_TIMEOUT_SEC, default 60).",
    )
    stdin: str = Field(
        default="",
        max_length=100_000,
        description="Optional standard input piped to the process.",
    )


# --------------------------------------------------------------------------- #
# System / clipboard / app launcher / shell (guardrail-wrapped tools)
# --------------------------------------------------------------------------- #
class GetSystemInfoArgs(BaseModel):
    """get_system_info takes no arguments."""


class ClipboardReadArgs(BaseModel):
    """clipboard_read takes no arguments."""


class ClipboardWriteArgs(BaseModel):
    text: str = Field(
        ...,
        max_length=200_000,
        description="Exact text to place on the Windows clipboard (replaces current contents).",
    )


class OpenAppArgs(BaseModel):
    app: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description=(
            "Friendly alias (brave, notepad, vscode/code, explorer, cmd, powershell, calculator, paint) "
            "or an explicit executable path (e.g. 'C:\\Program Files\\App\\app.exe')."
        ),
    )
    args: list[str] | None = Field(
        default=None,
        max_length=50,
        description="Optional list of arguments passed to the application.",
    )


class OpenUrlArgs(BaseModel):
    url: str = Field(
        ...,
        min_length=4,
        max_length=2000,
        description="Absolute http:// or https:// URL to open in a browser.",
    )
    browser: str = Field(
        default="brave",
        max_length=100,
        description="Browser to use: 'brave' (default), 'chrome', 'edge', 'firefox', or 'default'.",
    )
    fallback_to_default: bool = Field(
        default=False,
        description="If the requested browser is not installed, open the URL in the system default browser.",
    )


class RunCommandArgs(BaseModel):
    cmd: str = Field(
        ...,
        min_length=1,
        max_length=4000,
        description="Command line to run in PowerShell (e.g. 'git status' or 'python --version').",
    )
    cwd: str | None = Field(
        default=None,
        max_length=1000,
        description="Working directory; must already exist. Defaults to the Neutron project root.",
    )
    timeout: int = Field(
        default=30,
        ge=1,
        le=120,
        description="Hard timeout in seconds (default 30, maximum 120).",
    )
