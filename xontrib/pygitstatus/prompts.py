import contextlib
import os
import threading
from collections import Counter
from typing import NamedTuple

from pygit2 import (
    Commit,
    Diff,
    GitError,
)
from pygit2.enums import (
    DescribeStrategy,
    FileStatus,
)
from pygit2.repository import Repository as Repo
from xonsh.built_ins import XSH
from xonsh.prompt.base import (
    MultiPromptField,
    PromptField,
    PromptFields,
)
from xonsh.prompt.gitstatus import get_operations

# pylint: disable=no-name-in-module

### .venv/Lib/site-packages/xonsh/prompt/gitstatus.py

_STAGED = (
    FileStatus.INDEX_MODIFIED
    | FileStatus.INDEX_NEW
    | FileStatus.INDEX_RENAMED
    | FileStatus.INDEX_TYPECHANGE
    # Conflicts are intentionally excluded, unlike gitstatus
    # | FileStatus.CONFLICTED
)


class _Once:
    """Compute a value once, even when fields are rendered in several threads"""

    def __init__(self):
        self._lock = threading.Lock()
        self._done = False
        self._value = None

    def get(self, compute):
        with self._lock:
            if not self._done:
                with contextlib.suppress(GitError):
                    self._value = compute()
                self._done = True
        return self._value


def _shared(compute, ctx: PromptFields | None = None):
    """Result of compute(), shared by all fields of a single prompt render.

    Returns None if compute() raised GitError. xonsh clears the field cache
    before each prompt, which is also what discards these results.
    Each compute function opens its own Repo, so that libgit2 objects are not
    shared between threads ($ENABLE_ASYNC_PROMPT).
    """
    if ctx is None:
        ctx = XSH.env['PROMPT_FIELDS']  # type: ignore
    key = f'pygitstatus.{compute.__name__}'
    return ctx._cache.setdefault(key, _Once()).get(compute)


class _Status(NamedTuple):
    total: int
    staged: int
    conflicts: int
    changed: int
    deleted: int
    untracked: int


def _status() -> _Status:
    entries = Repo('.').status()
    # few distinct flag combinations exist, so test each only once
    flag_counts = Counter(entries.values())

    def count(mask: FileStatus) -> int:
        return sum(n for flags, n in flag_counts.items() if flags & mask)

    return _Status(
        total=len(entries),
        staged=count(_STAGED),
        conflicts=count(FileStatus.CONFLICTED),
        changed=count(FileStatus.WT_MODIFIED),
        deleted=count(FileStatus.WT_DELETED),
        untracked=count(FileStatus.WT_NEW),
    )


def _set_status_count(fld: PromptField, ctx: PromptFields, name: str):
    status = _shared(_status, ctx)
    count = getattr(status, name) if status else 0
    fld.value = str(count) if count else ''


def _ahead_behind() -> tuple[int, int]:
    repo = Repo('.')
    local_commit = repo.head.target
    local_branch = repo.branches.get(repo.head.shorthand)
    if local_branch is not None and (upstream := local_branch.upstream) is not None:
        return repo.ahead_behind(local_commit, upstream.target)
    return (0, 0)


def _diff_stats() -> tuple[int, int]:
    diff = Repo('.').diff()
    if isinstance(diff, Diff):
        stats = diff.stats
        return (stats.insertions, stats.deletions)
    return (0, 0)


def _head_shorthand() -> str:
    return Repo('.').head.shorthand


def _head_short_id() -> str:
    return Repo('.').head.peel(Commit).short_id


def _describe_tags() -> str:
    return Repo('.').describe(describe_strategy=DescribeStrategy.TAGS)


@PromptField.wrap(prefix='↑·', info='ahead', name='pygitstatus.ahead')
def ahead(fld: PromptField, ctx: PromptFields):
    count = (_shared(_ahead_behind, ctx) or (0, 0))[0]
    fld.value = str(count) if count else ''


@PromptField.wrap(prefix='↓·', info='behind', name='pygitstatus.behind')
def behind(fld: PromptField, ctx: PromptFields):
    count = (_shared(_ahead_behind, ctx) or (0, 0))[1]
    fld.value = str(count) if count else ''


@PromptField.wrap(prefix='{CYAN}', info='branch', name='pygitstatus.branch')
def branch(fld: PromptField, ctx: PromptFields):
    fld.value = _shared(_head_shorthand, ctx) or ''


def branch_bg_color() -> str:
    status = _shared(_status)
    if status is None:
        return '{BACKGROUND_YELLOW}'
    return '{BACKGROUND_RED}' if status.total else '{BACKGROUND_GREEN}'


def branch_color() -> str:
    status = _shared(_status)
    if status is None:
        return '{BOLD_INTENSE_YELLOW}'
    return '{BOLD_INTENSE_RED}' if status.total else '{BOLD_INTENSE_GREEN}'


@PromptField.wrap(prefix="{BLUE}+", suffix="{RESET}", info="changed",
                  name='pygitstatus.changed')
def changed(fld: PromptField, ctx: PromptFields):
    _set_status_count(fld, ctx, 'changed')


@PromptField.wrap(
    prefix="{RED}×",  # noqa: RUF001
    suffix="{RESET}",
    info="conflicts",
    name='pygitstatus.conflicts',
)
def conflicts(fld: PromptField, ctx: PromptFields):
    # NOTE: gitstatus does not include conflicted files when both are added
    #       to the index and the working tree
    #       pygitstatus will though
    #       This is an intentional difference
    _set_status_count(fld, ctx, 'conflicts')


@PromptField.wrap(prefix='{BOLD_GREEN}', suffix='{RESET}', symbol='✓',
                  name='pygitstatus.clean')
def clean(fld: PromptField, ctx: PromptFields):

    # symbol attribute is auto-populated by wrap function
    symbol: str
    symbol = fld.symbol  # type: ignore

    status = _shared(_status, ctx)
    fld.value = symbol if status and not status.total else ''


def curr_branch() -> str | None:
    # cheap, and not shared so that direct callers always get the current branch
    with contextlib.suppress(GitError):
        return _head_shorthand()


@PromptField.wrap(prefix="{RED}-", suffix="{RESET}", info="deleted",
                  name='pygitstatus.deleted')
def deleted(fld: PromptField, ctx: PromptFields):
    _set_status_count(fld, ctx, 'deleted')


@PromptField.wrap(prefix="{CYAN}+", suffix="{RESET}", name='pygitstatus.lines_added')
def lines_added(fld: PromptField, ctx: PromptFields):
    inserts = (_shared(_diff_stats, ctx) or (0, 0))[0]
    fld.value = str(inserts) if inserts > 0 else ''


@PromptField.wrap(prefix="{INTENSE_RED}-", suffix="{RESET}",
                  name='pygitstatus.lines_deleted')
def lines_deleted(fld: PromptField, ctx: PromptFields):
    deletes = (_shared(_diff_stats, ctx) or (0, 0))[1]
    fld.value = str(deletes) if deletes > 0 else ''


@PromptField.wrap(name='pygitstatus.numstat')
def numstat(fld: PromptField, ctx: PromptFields):
    fld.value = str(_shared(_diff_stats, ctx) or (0, 0))


# xonsh's gitstatus.operations is not reused since it runs `git rev-parse`
@PromptField.wrap(prefix="{CYAN}", separator="|", name='pygitstatus.operations')
def operations(fld: PromptField, ctx: PromptFields):
    separator: str = fld.separator  # type: ignore
    op = ''
    with contextlib.suppress(GitError):
        op = separator.join(get_operations(Repo('.').path))
    # assigned once, another thread may be reading it ($ENABLE_ASYNC_PROMPT)
    fld.value = separator + op if op else ''


@PromptField.wrap(name='pygitstatus.repo_path')
def repo_path(fld: PromptField, ctx: PromptFields):
    fld.value = ''
    with contextlib.suppress(GitError):
        repo = Repo('.')

        # this returns `.git` in most cases, should it
        # just return the relative basedir?
        fld.value = os.path.relpath(repo.path)


@PromptField.wrap(prefix=':', name='pygitstatus.short_head')
def short_head(fld: PromptField, ctx: PromptFields):
    fld.value = _shared(_head_short_id, ctx) or ''


@PromptField.wrap(prefix="{RED}●", suffix="{RESET}", info="staged",
                  name='pygitstatus.staged')
def staged(fld: PromptField, ctx: PromptFields):
    # NOTE: Conflict files are intentionally excluded from the staged count.
    #       This is an intentional difference from gitstatus.
    _set_status_count(fld, ctx, 'staged')


@PromptField.wrap(prefix="⚑", name='pygitstatus.stash_count')
def stash_count(fld: PromptField, ctx: PromptFields):
    fld.value = ''
    with contextlib.suppress(GitError):
        repo = Repo('.')
        _stash_count = len(repo.listall_stashes())
        if _stash_count > 0:
            fld.value = str(_stash_count)


@PromptField.wrap(name='pygitstatus.tag')
def tag(fld: PromptField, ctx: PromptFields):
    fld.value = _shared(_describe_tags, ctx) or ''


@PromptField.wrap(name='pygitstatus.tag_or_hash')
def tag_or_hash(fld: PromptField, ctx: PromptFields):
    fld.value = (_shared(_describe_tags, ctx)
                 or _shared(_head_short_id, ctx) or '')


@PromptField.wrap(prefix="…", info="untracked", name='pygitstatus.untracked')
def untracked(fld: PromptField, ctx: PromptFields):
    _set_status_count(fld, ctx, 'untracked')


class PyGitStatus(MultiPromptField):
    """Return str `BRANCH|OPERATOR|numbers`"""

    # NOTE: gitstatus does not include conflicted files when both are added
    #       to the index and the working tree
    # assert PromptFormatter()('{pygitstatus}') == PromptFormatter()('{gitstatus}')
    # This comes from git status --porcelain
    # @ git status --porcelain
    # AM changed_file.txt
    # AA conflict_file.txt
    # AD deleted.txt
    # ?? untracked.txt
    # ----
    # Since conflict_file.txt is added in both the index and the working tree,
    # pygitstatus intentionally differs from gitstatus in this case
    # pygitstatus also intentionally excludes conflicted files from the staged count

    _name = 'pygitstatus'
    fragments = (
        ".branch",
        ".ahead",
        ".behind",
        ".operations",
        "{RESET}|",
        ".staged",
        ".conflicts",
        ".changed",
        ".deleted",
        ".untracked",
        ".stash_count",
        ".lines_added",
        ".lines_removed",
        ".clean",
    )
    hidden = (
        ".lines_added",
        ".lines_removed",
    )
    """These fields will not be processed for the result"""

    def get_frags(self, env):
        for frag in self.fragments:
            if frag in self.hidden:
                continue
            yield frag


pygitstatus = PyGitStatus()
