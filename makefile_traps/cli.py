"""Scan Makefiles for the mistakes that don't error.

A Makefile rarely fails where you think it fails. ``make clean``
prints "clean is up to date" because a directory named clean exists.
``awk '{print $1}'`` prints whole lines because make ate the ``$1``
before the shell ever saw it. A ``cd`` on its own recipe line changes
directory for a shell that immediately exits. None of these raise an
error when you write them; they just do something else.

makefile-traps is a focused trap-finder for that class of bug. It is
not a full GNU make parser and not a checkmake replacement: it scans
logical lines, tracks variable assignments (and their flavor),
targets, prerequisites, .PHONY declarations and recipe lines, which
is enough to catch the traps below with few false positives, and no
more. Standard library only, and it never runs make or executes
anything in the files it scans.
"""

import argparse
import json
import os
import re
import sys
from typing import List, NamedTuple, Optional, Tuple

__version__ = "0.1.0"

SEVERITY_RANK = {"error": 0, "warning": 1, "info": 2}

# Targets that are verbs, not files. If one of these is not declared
# .PHONY, a stray file or directory with the same name makes make
# consider it up to date and skip the recipe. Deliberately
# conservative: build, docs, release and examples are often real
# directories, so they are not on this list.
COMMON_PHONY = {
    "all", "check", "clean", "coverage", "default", "deploy", "dev",
    "dist", "fmt", "format", "help", "install", "lint", "run",
    "serve", "test", "uninstall", "watch",
}

# Names that suggest a setup step other prerequisites depend on.
SETUP_PREREQS = {
    "build-dir", "builddir", "codegen", "dir", "dirs", "gen",
    "generate", "generated", "mkdir", "mkdirs", "prep", "prepare",
    "setup",
}

FILE_EXTENSIONS = {
    ".a", ".bin", ".class", ".d", ".dll", ".dylib", ".elf", ".exe",
    ".lo", ".o", ".obj", ".out", ".pyc", ".so", ".wasm",
}

# Extensions that normally only exist after a build has run, so a
# $(wildcard ...) over them at parse time sees a clean tree (or last
# week's leftovers), never the files this build is about to make.
GENERATED_EXTENSIONS = FILE_EXTENSIONS

MAKE_FUNCTIONS = {
    "abspath", "addprefix", "addsuffix", "and", "basename", "call",
    "dir", "error", "eval", "file", "filter", "filter-out",
    "firstword", "flavor", "foreach", "guile", "if", "info",
    "intcmp", "join", "lastword", "let", "notdir", "or", "origin",
    "patsubst", "realpath", "shell", "sort", "strip", "subst",
    "suffix", "warning", "wildcard", "word", "wordlist", "words",
}

# Variables make itself, the environment or the command line can
# plausibly supply, so referencing them before any assignment in the
# file is not by itself a trap.
BUILTIN_VARS = {
    ".DEFAULT_GOAL", ".FEATURES", ".INCLUDE_DIRS", ".LOADED",
    ".RECIPEPREFIX", ".SHELLFLAGS", ".VARIABLES", "CURDIR", "HOME",
    "HOSTNAME", "LANG", "LC_ALL", "LOGNAME", "MAKE", "MAKECMDGOALS",
    "MAKEFLAGS", "MAKEFILE_LIST", "MAKELEVEL", "MAKE_VERSION",
    "OLDPWD", "PATH", "PWD", "SHELL", "TERM", "USER",
}

# Commands whose failure should stop the build. A leading "-" recipe
# prefix or a trailing "|| true" on one of these turns a broken build
# green. Cleanup commands (rm, mkdir, kill, grep, ...) are not here:
# ignoring their failure is usually the point.
IMPORTANT_COMMANDS = {
    "$(MAKE)", "ar", "bazel", "c++", "cargo", "cc", "clang",
    "clang++", "cmake", "ctest", "dotnet", "g++", "gcc", "gmake",
    "go", "gradle", "java", "javac", "ld", "make", "mvn", "ninja",
    "npm", "pnpm", "py.test", "pytest", "ranlib", "yarn",
}

SHELL_COMMANDS = {
    "[", "[[", "alias", "ar", "awk", "bash", "cargo", "case", "cat",
    "cc", "cd", "chmod", "chown", "clang", "cmake", "cp", "curl",
    "docker", "echo", "eval", "exec", "exit", "export", "for",
    "g++", "gcc", "git", "go", "grep", "if", "install", "java",
    "javac", "kubectl", "ld", "ln", "local", "make", "mkdir", "mv",
    "node", "npm", "perl", "pip", "pip3", "popd", "printf", "pushd",
    "pwd", "python", "python3", "read", "return", "rm", "rmdir",
    "ruby", "sed", "set", "sh", "shift", "source", "tar", "test",
    "touch", "trap", "umask", "unexport", "unset", "unzip", "wget",
    "while", "yarn", "zip", ".",
}

ASSIGN_RE = re.compile(
    r"^[ ]*((?:export|override|private)[ ]+)*"
    r"([A-Za-z0-9_][A-Za-z0-9_.\-]*)[ ]*"
    r"(::=|:=|\?=|\+=|!=|=)[ ]?(.*)$")
DEFINE_RE = re.compile(
    r"^[ ]*define[ ]+([A-Za-z0-9_][A-Za-z0-9_.\-]*)"
    r"(?:[ ]*(::=|:=|\?=|\+=|=))?[ ]*$")
TARGET_SPECIFIC_RE = re.compile(
    r"^([^:=#]+?)[ ]*:[ ]*"
    r"((?:export|override|private)[ ]+)*"
    r"([A-Za-z0-9_][A-Za-z0-9_.\-]*)[ ]*"
    r"(::=|:=|\?=|\+=|!=|=)[ ]?(.*)$")
CONDITIONAL_RE = re.compile(
    r"^[ ]*(ifeq|ifneq|ifdef|ifndef|else|endif)\b")
INCLUDE_RE = re.compile(r"^[ ]*(-?include|sinclude)[ ]+")
DIRECTIVE_RE = re.compile(
    r"^[ ]*(export|unexport|vpath|define|endef|ifeq|ifneq|ifdef|"
    r"ifndef|else|endif)\b")
REF_RE = re.compile(
    r"\$[\(\{]([A-Za-z0-9_][A-Za-z0-9_.\-]*)"
    r"(?=[\)\}: \t])")
SINGLE_REF_RE = re.compile(r"\$([A-Za-z0-9_])")
AUTOMATIC_RE = re.compile(
    r"\$[@%<?^+*]|\$[\(\{][@%<?^+*][DF]?[\)\}]")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3}"
                          r"(?:[0-9a-fA-F]{2})?)?\b")


class Finding(NamedTuple):
    file: str
    line: int
    severity: str  # "error", "warning" or "info"
    code: str
    message: str

    def __str__(self):
        return "%s:%d: %s %s: %s" % (self.file, self.line,
                                     self.severity, self.code,
                                     self.message)

    def as_dict(self):
        return {"file": self.file, "line": self.line,
                "severity": self.severity, "code": self.code,
                "message": self.message}


# ------------------------------------------------------------------
# Small text helpers
# ------------------------------------------------------------------

def _strip_make_comment(text):
    """Split at the first unescaped #: make starts a comment there
    even inside quotes, which is itself one of the traps."""
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            i += 2
            continue
        if text[i] == "#":
            return text[:i], text[i:]
        i += 1
    return text, None


def _strip_shell_comment(text):
    """Remove a shell comment (# at the start of a word, outside
    quotes) from a recipe line, for command-shape checks only.
    Make expansion still happens inside shell comments, so the
    dollar and $(shell) checks use the raw line."""
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote == "'":
            if c == "'":
                quote = None
        elif quote == '"':
            if c == "\\":
                i += 1
            elif c == '"':
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "\\":
            i += 1
        elif c == "#" and (i == 0 or text[i - 1] in " \t;&|()"):
            return text[:i]
        i += 1
    return text


def _refs(text):
    """Variable names referenced by $(NAME), ${NAME}, $(NAME:.o=.d)
    or $x in text. Function names and $$ escapes are excluded."""
    text = text.replace("$$", "\x00\x00")
    names = []
    for match in REF_RE.finditer(text):
        name = match.group(1)
        if name not in MAKE_FUNCTIONS and name not in names:
            names.append(name)
    for match in SINGLE_REF_RE.finditer(text):
        # $x is a reference to the one-letter variable x, but the
        # x in $(x) was already counted above.
        if match.start() > 0 and text[match.start() - 1] in "({":
            continue
        name = match.group(1)
        if name not in names:
            names.append(name)
    return names


def _function_args(text, func):
    """Argument strings of every $(func ...) / ${func ...} call,
    balancing nested parentheses. $$ escapes are ignored."""
    args = []
    i = 0
    while i < len(text) - 1:
        if text[i] == "$" and text[i + 1] == "$":
            i += 2
            continue
        if text[i] == "$" and text[i + 1] in "({":
            close = ")" if text[i + 1] == "(" else "}"
            j = i + 2
            while j < len(text) and (text[j].isalnum()
                                     or text[j] in "_-"):
                j += 1
            if text[i + 2:j] == func and j < len(text) \
                    and text[j] in " \t":
                depth = 1
                k = j
                while k < len(text) and depth:
                    if text[k] in "({":
                        depth += 1
                    elif text[k] in ")}":
                        depth -= 1
                    k += 1
                args.append(text[j:k - 1].strip())
                i = k
                continue
        i += 1
    return args


def _split_tokens(text):
    """Whitespace-split keeping $(...) groups together."""
    tokens = []
    depth = 0
    current = []
    for c in text:
        if c in "({":
            depth += 1
        elif c in ")}":
            depth = max(0, depth - 1)
        if c in " \t" and depth == 0:
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(c)
    if current:
        tokens.append("".join(current))
    return tokens


def _segments(body):
    """Split a recipe line into shell command segments on ;, &&,
    ||, | and &, outside quotes and $(...). Returns a list of
    (segment, separator_after)."""
    segs = []
    quote = None
    depth = 0
    start = 0
    i = 0
    while i < len(body):
        c = body[i]
        if quote == "'":
            if c == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if c == "\\":
                i += 2
                continue
            if c == '"':
                quote = None
            i += 1
            continue
        if c in "'\"":
            quote = c
        elif c == "\\":
            i += 2
            continue
        elif c == "$" and i + 1 < len(body) \
                and body[i + 1] in "({":
            depth += 1
            i += 2
            continue
        elif c in ")}" and depth:
            depth -= 1
        elif depth == 0 and body.startswith("&&", i):
            segs.append((body[start:i], "&&"))
            i += 2
            start = i
            continue
        elif depth == 0 and body.startswith("||", i):
            segs.append((body[start:i], "||"))
            i += 2
            start = i
            continue
        elif depth == 0 and c in ";|&":
            segs.append((body[start:i], c))
            i += 1
            start = i
            continue
        i += 1
    segs.append((body[start:], None))
    return [(seg.strip(), sep) for seg, sep in segs if seg.strip()]


def _command_name(segment):
    """First real command word of a shell segment, skipping recipe
    prefixes, environment assignments and sudo/command/time."""
    tokens = _split_tokens(segment.strip().lstrip("@-+ \t"))
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx].strip("'\"")
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            idx += 1
            continue
        if tok in ("sudo", "command", "time", "nice", "env"):
            idx += 1
            continue
        if tok.startswith("$(MAKE)") or tok.startswith("${MAKE}"):
            return "$(MAKE)"
        if tok.startswith(("./", "../")):
            return tok
        return os.path.basename(tok)
    return ""


def _looks_like_shell_command(stripped):
    if not stripped:
        return False
    first = _split_tokens(stripped)[0].strip("'\"")
    if first.startswith(("./", "../", "/")):
        return True
    if os.path.basename(first) in SHELL_COMMANDS:
        return True
    return any(mark in stripped for mark in ("&&", "||", "$("))


def _creates_target(recipe_bodies, target):
    """True if a recipe plausibly creates the file named target
    (or $@, which is the same file)."""
    names = [re.escape(target), r"\$@"]
    for body in recipe_bodies:
        for name in names:
            if re.search(r"(?:^|[\s;|&])(?:>>?[ ]*|-o[ ]+|"
                         r"--output=|touch[ ]+|"
                         r"mkdir(?:[ ]+-[a-zA-Z]+)*[ ]+|"
                         r"tee(?:[ ]+-[a-zA-Z]+)*[ ]+)"
                         + name + r"(?:$|[\s;|&])", body):
                return True
            if re.search(r"(?:^|[\s;|&])(?:cp|mv|install|ln)\b"
                         r"[^;|&]*[ ]" + name + r"[ ]*(?:$|[;|&])",
                         body):
                return True
    return False


_MUTATING_RE = re.compile(
    r"(?:^|[\s;|&])(?:rm|mv|cp|mkdir|rmdir|touch|ln|install|chmod|"
    r"chown|tee|unzip)\b"
    r"|(?:^|[\s;|&])sed\b[^;|&]*[ ]-i\b"
    r"|(?:^|[\s;|&])git[ ]+(?:clone|checkout|pull|push|commit|"
    r"reset|clean)\b"
    r"|(?:^|[\s;|&])(?:curl|wget)\b[^;|&]*(?:[ ]-o\b|[ ]-O\b|>)"
    r"|>>?[ ]*(?!/dev/null\b|&)[^\s;|&]"
    r"|(?:^|[\s;|&])dd\b[^;|&]*\bof=")


def _is_mutating(shell_arg):
    return bool(_MUTATING_RE.search(shell_arg))


# ------------------------------------------------------------------
# Logical lines: backslash-newline continuations joined, define
# bodies left alone (their contents are literal text, not rules).
# ------------------------------------------------------------------

def _physical_lines(text):
    lines = text.split("\n")
    if lines and lines[-1] == "" and text.endswith("\n"):
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line
            for line in lines]


def _logical_lines(text):
    """Return (logical, physical) where logical is a list of
    (lineno, text, in_define) and physical a list of
    (lineno, text, in_define)."""
    physical = []
    in_define = False
    for idx, line in enumerate(_physical_lines(text)):
        stripped = line.strip()
        if in_define:
            physical.append((idx + 1, line, True))
            if stripped == "endef":
                in_define = False
            continue
        physical.append((idx + 1, line, False))
        if DEFINE_RE.match(line):
            in_define = True
    logical = []
    i = 0
    while i < len(physical):
        lineno, line, defined = physical[i]
        if defined:
            logical.append((lineno, line, True))
            i += 1
            continue
        joined = line
        while joined.endswith("\\") and i + 1 < len(physical) \
                and not physical[i + 1][2]:
            i += 1
            joined = joined[:-1] + " " + physical[i][1].lstrip(" \t")
        logical.append((lineno, joined, False))
        i += 1
    return logical, physical


def _find_rule_colon(text):
    """Index of the colon separating targets from prerequisites,
    skipping colons inside $(...) and the := of an assignment.
    Returns (index, double_colon) or (None, False)."""
    depth = 0
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            i += 2
            continue
        if c == "#" and depth == 0:
            return None, False
        if c in "({":
            depth += 1
        elif c in ")}":
            depth = max(0, depth - 1)
        elif c == ":" and depth == 0:
            if text.startswith("::=", i):
                return None, False
            if i + 1 < len(text) and text[i + 1] == "=":
                return None, False
            if i + 1 < len(text) and text[i + 1] == ":":
                return i, True
            return i, False
        i += 1
    return None, False


def _split_outside(text, sep):
    """Split on sep outside $(...) groups; returns (before, after)
    with after None when sep is absent."""
    depth = 0
    i = 0
    while i < len(text):
        c = text[i]
        if c in "({":
            depth += 1
        elif c in ")}":
            depth = max(0, depth - 1)
        elif c == sep and depth == 0:
            return text[:i], text[i + 1:]
        i += 1
    return text, None


# ------------------------------------------------------------------
# The scan
# ------------------------------------------------------------------

def scan_text(text, filename="<stdin>"):
    findings = []

    def add(line, severity, code, message):
        findings.append(Finding(filename, line, severity, code,
                                message))

    logical, physical = _logical_lines(text)

    # A backslash followed by spaces does not continue the line.
    # The next line is read as a separate statement, which is how
    # "missing separator" errors (or a second, separate shell)
    # appear out of nowhere.
    for lineno, line, in_define in physical:
        if in_define or line.strip().startswith("#"):
            continue
        if re.search(r"\\[ \t]+$", line):
            add(lineno, "warning", "trailing-backslash-space",
                "backslash followed by trailing whitespace does not "
                "continue the line: the backslash must be the very "
                "last character, so the next line is read as a "
                "separate statement (a confusing 'missing "
                "separator' error, or a separate shell in a recipe)")

    # .RECIPEPREFIX changes what starts a recipe line.
    recipe_prefix = "\t"
    for _lineno, line, in_define in logical:
        if in_define:
            continue
        match = ASSIGN_RE.match(line)
        if match and match.group(2) == ".RECIPEPREFIX":
            value = _strip_make_comment(match.group(4))[0].strip()
            if value:
                recipe_prefix = value[0]
            break

    assignments = []   # dicts, see below
    var_state = {}     # name -> {flavor, first_line, conditional}
    target_defs = []   # dicts, in file order
    targets = {}       # name -> [def, ...]
    phony = {}         # name -> line of .PHONY declaration
    oneshell_global = False
    oneshell_targets = set()
    delete_global = False
    delete_targets = set()
    ignore_global = False
    check_items = []   # deferred dollar/shell/automatic/wildcard
    current_defs = []
    conditional_depth = 0
    seen_include = False

    def new_def(name, lineno, prereqs, order_only, double_colon):
        entry = {"name": name, "line": lineno, "prereqs": prereqs,
                 "order_only": order_only,
                 "double_colon": double_colon,
                 "conditional": conditional_depth > 0,
                 "recipe": []}  # list of (lineno, body)
        target_defs.append(entry)
        targets.setdefault(name, []).append(entry)
        return entry

    def record_recipe(lineno, body, defs):
        for entry in defs:
            entry["recipe"].append((lineno, body))
        check_items.append({
            "line": lineno, "text": body, "context": "recipe",
            "targets": [d["name"] for d in defs],
            "automatic": False, "wildcard": False, "shell": True})

    def check_hash(raw, lineno, what):
        """Unescaped # where it truncates something the author
        probably meant to keep: inside quotes, glued to a word, or
        a hex color as the whole value."""
        quote = None
        i = 0
        while i < len(raw):
            c = raw[i]
            if c == "\\" and i + 1 < len(raw):
                i += 2
                continue
            if c in "'\"" and quote is None:
                quote = c
            elif c == quote:
                quote = None
            elif c == "#":
                before = raw[:i]
                after = raw[i:]
                if quote is not None:
                    add(lineno, "warning", "hash-in-value",
                        "'#' inside quotes still starts a comment "
                        "for make, which does not know shell quoting: "
                        "the %s is cut off here and the rest is "
                        "discarded -- escape it as \\# if the # is "
                        "meant literally" % what)
                elif before.strip() and not before[-1] in " \t":
                    add(lineno, "warning", "hash-in-value",
                        "'#' glued to the %s starts a comment for "
                        "make, so everything from the # on is "
                        "discarded -- escape it as \\# if the # is "
                        "meant literally" % what)
                elif not before.strip() and HEX_COLOR_RE.match(after):
                    add(lineno, "warning", "hash-in-value",
                        "this looks like a hex color, but '#' starts "
                        "a comment for make, so the %s is empty -- "
                        "escape it as \\#%s"
                        % (what, after[1:].split()[0]))
                return
            i += 1

    for lineno, raw, in_define in logical:
        stripped = raw.strip()
        if in_define or not stripped or stripped.startswith("#"):
            continue

        # Recipe line?
        if raw.startswith(recipe_prefix) and recipe_prefix != " ":
            record_recipe(lineno, raw[len(recipe_prefix):],
                          current_defs)
            continue

        cond = CONDITIONAL_RE.match(raw)
        if cond:
            word = cond.group(1)
            if word in ("ifeq", "ifneq", "ifdef", "ifndef"):
                conditional_depth += 1
            elif word == "endif":
                conditional_depth = max(0, conditional_depth - 1)
            check_items.append({
                "line": lineno, "text": raw, "context": "directive",
                "targets": [], "automatic": True,
                "wildcard": True, "shell": True})
            continue  # recipes may resume after endif

        if INCLUDE_RE.match(raw):
            seen_include = True
            current_defs = []
            check_items.append({
                "line": lineno, "text": raw, "context": "directive",
                "targets": [], "automatic": True,
                "wildcard": True, "shell": True})
            continue

        define = DEFINE_RE.match(raw)
        if define:
            name = define.group(1)
            op = define.group(2) or "="
            flavor = "simple" if op in (":=", "::=") else "recursive"
            assignments.append({
                "name": name, "op": "define", "value": "",
                "line": lineno, "conditional": conditional_depth > 0,
                "override": False, "include_before": seen_include,
                "flavor_before": var_state.get(name, {}).get("flavor"),
                "flavor_after": flavor, "refs": []})
            if name not in var_state:
                var_state[name] = {
                    "flavor": flavor, "first_line": lineno,
                    "conditional": conditional_depth > 0}
            else:
                var_state[name]["flavor"] = flavor
            current_defs = []
            continue

        if DIRECTIVE_RE.match(raw) and not ASSIGN_RE.match(raw):
            current_defs = []
            continue

        assign = ASSIGN_RE.match(raw)
        if assign:
            prefixes, name, op, raw_value = assign.groups()
            prefixes = prefixes or ""
            value = _strip_make_comment(raw_value)[0].strip()
            state = var_state.get(name)
            flavor_before = state["flavor"] if state else None
            if op in (":=", "::=", "!="):
                flavor_after = "simple"
            elif op == "+=":
                flavor_after = flavor_before or "recursive"
            elif op == "?=" and state:
                flavor_after = flavor_before
            else:
                flavor_after = "recursive"
            record = {
                "name": name, "op": op, "value": value,
                "line": lineno, "conditional": conditional_depth > 0,
                "override": "override" in prefixes,
                "include_before": seen_include,
                "flavor_before": flavor_before,
                "flavor_after": flavor_after,
                "refs": _refs(value)}
            assignments.append(record)
            current_defs = []

            if not name.startswith("."):
                check_hash(raw_value, lineno, "value")
                immediate = op in (":=", "::=", "!=") or (
                    op == "+=" and flavor_before == "simple")
                check_items.append({
                    "line": lineno, "text": value,
                    "context": "assignment", "op": op,
                    "flavor_before": flavor_before,
                    "flavor_after": flavor_after, "targets": [],
                    "automatic": immediate, "wildcard": immediate,
                    "shell": True})
                if op == "?=" and state \
                        and conditional_depth == 0 \
                        and not state["conditional"]:
                    add(lineno, "warning",
                        "conditional-assignment-ignored",
                        "%s was already set on line %d, so this ?= "
                        "does nothing at all: ?= only assigns when "
                        "the variable is still undefined (an empty "
                        "value counts as defined) -- use = or := to "
                        "replace it, or delete the earlier assignment"
                        % (name, state["first_line"]))
                recursive = op == "=" or (
                    op == "+=" and flavor_after == "recursive") or (
                    op == "?=" and not state)
                if recursive and name in record["refs"]:
                    add(lineno, "error", "recursive-self-reference",
                        "%s refers to itself with %s, so expanding it "
                        "never terminates: make stops with \"Recursive "
                        "variable '%s' references itself\" -- use := "
                        "to capture the old value, or += on a "
                        "simply-expanded variable"
                        % (name, op, name))
            if op == "?=" and state:
                pass  # ignored; state unchanged
            elif state:
                state["flavor"] = flavor_after
            else:
                var_state[name] = {
                    "flavor": flavor_after, "first_line": lineno,
                    "conditional": conditional_depth > 0}
            continue

        # An indented shell command where a recipe is expected is
        # the classic spaces-instead-of-a-tab, even if it happens
        # to contain a colon.
        if raw.startswith(" ") and current_defs \
                and recipe_prefix == "\t" \
                and _looks_like_shell_command(stripped):
            add(lineno, "error", "spaces-not-tab",
                "recipe lines must start with a tab, not spaces: "
                "make reads this as a new statement and stops with "
                "\"missing separator\" (editors that expand tabs "
                "cause this silently) -- indent with a real tab, "
                "or set .RECIPEPREFIX")
            continue

        specific = TARGET_SPECIFIC_RE.match(raw)
        colon, double_colon = _find_rule_colon(raw)
        if specific and colon is not None:
            # target: VAR = value -- a target-specific variable.
            # The recipe that follows belongs to that target.
            names = _split_tokens(
                _strip_make_comment(specific.group(1))[0])
            current_defs = [new_def(name, lineno, [], [], False)
                            for name in names]
            continue

        if colon is not None:
            targets_part = raw[:colon]
            rest = raw[colon + (2 if double_colon else 1):]
            prereq_part, inline = _split_outside(rest, ";")
            check_hash(prereq_part, lineno, "prerequisite list")
            prereq_text = _strip_make_comment(prereq_part)[0]
            normal, order_only = _split_outside(prereq_text, "|")
            prereqs = _split_tokens(normal)
            order_tokens = _split_tokens(order_only or "")
            names = _split_tokens(
                _strip_make_comment(targets_part)[0])
            check_items.append({
                "line": lineno,
                "text": targets_part + ":" + prereq_part,
                "context": "prerequisite", "targets": names,
                "automatic": True, "wildcard": True, "shell": True})
            current_defs = []
            for name in names:
                if name == ".PHONY":
                    for token in prereqs + order_tokens:
                        phony.setdefault(token, lineno)
                    current_defs.append(
                        new_def(name, lineno, prereqs,
                                order_tokens, double_colon))
                elif name == ".ONESHELL":
                    if prereqs:
                        oneshell_targets.update(prereqs)
                    else:
                        oneshell_global = True
                    current_defs.append(
                        new_def(name, lineno, prereqs,
                                order_tokens, double_colon))
                elif name == ".DELETE_ON_ERROR":
                    if prereqs:
                        delete_targets.update(prereqs)
                    else:
                        delete_global = True
                    current_defs.append(
                        new_def(name, lineno, prereqs,
                                order_tokens, double_colon))
                elif name == ".IGNORE":
                    if not prereqs:
                        ignore_global = True
                    current_defs.append(
                        new_def(name, lineno, prereqs,
                                order_tokens, double_colon))
                else:
                    current_defs.append(
                        new_def(name, lineno, prereqs,
                                order_tokens, double_colon))
            if inline is not None and inline.strip():
                record_recipe(lineno, inline.strip(), current_defs)
            continue

        if raw.startswith(" ") and current_defs \
                and recipe_prefix == "\t":
            add(lineno, "error", "spaces-not-tab",
                "recipe lines must start with a tab, not spaces: "
                "make reads this as a new statement and stops with "
                "\"missing separator\" (editors that expand tabs "
                "cause this silently) -- indent with a real tab, "
                "or set .RECIPEPREFIX")
            continue

        # Anything else is a syntax error make will report itself,
        # or a construct outside this tool's scope.
        current_defs = []

    defined_names = {a["name"] for a in assignments}
    reported = set()  # (line, code) already emitted in post checks

    def add_once(line, severity, code, message):
        if (line, code) in reported:
            return
        reported.add((line, code))
        add(line, severity, code, message)

    # --- deferred expansion checks --------------------------------
    for item in check_items:
        lineno = item["line"]
        text = item["text"]

        # Single $ where the shell needed $$. Make expands $1 as
        # the variable named "1" and $HOME as $(H)OME, before the
        # shell (and its quotes) ever get a say.
        i = 0
        while i < len(text) - 1:
            if text[i] != "$":
                i += 1
                continue
            nxt = text[i + 1]
            if nxt == "$" or nxt in "({":
                i += 2
                continue
            if i > 0 and text[i - 1] == "\\":
                i += 2
                continue
            if nxt.isdigit():
                add_once(
                    lineno, "warning", "shell-dollar-escape",
                    "$%s is expanded by make (as the variable named "
                    "\"%s\", normally empty) before the shell sees "
                    "it, and shell quotes do not protect it: "
                    "awk '{print $%s}' prints whole lines -- write "
                    "$$%s for the shell's own $%s"
                    % (nxt, nxt, nxt, nxt, nxt))
                break
            if nxt.isalpha() or nxt == "_":
                j = i + 1
                while j < len(text) and (text[j].isalnum()
                                         or text[j] == "_"):
                    j += 1
                word = text[i + 1:j]
                if len(word) == 1 and word in defined_names:
                    i = j
                    continue
                if len(word) == 1:
                    add_once(
                        lineno, "warning", "shell-dollar-escape",
                        "$%s is expanded by make as its own "
                        "one-letter variable %s (not set in this "
                        "file, so empty) before the shell sees it -- "
                        "write $$%s if the shell variable is meant, "
                        "or $(%s) if the make variable is"
                        % (word, word, word, word))
                else:
                    add_once(
                        lineno, "warning", "shell-dollar-escape",
                        "$%s is not a make variable reference: make "
                        "expands $%s (its one-letter variable %s) "
                        "and leaves \"%s\" as literal text, before "
                        "the shell sees it -- write $$%s for the "
                        "shell variable, or $(%s) for the make one"
                        % (word, word[0], word[0], word[1:], word,
                           word))
                break
            i += 1

        if item["automatic"]:
            match = AUTOMATIC_RE.search(text.replace("$$", "\x00\x00"))
            if match:
                where = {
                    "assignment": "in a simply-expanded (:=) "
                                  "assignment",
                    "prerequisite": "in a target or prerequisite "
                                    "list",
                    "directive": "in this directive",
                }.get(item["context"], "here")
                add_once(
                    lineno, "warning",
                    "automatic-variable-outside-recipe",
                    "%s %s expands to empty: automatic variables "
                    "like $@, $< and $^ only have values inside a "
                    "recipe, while the target is being built -- "
                    "move it into the recipe, or name the file "
                    "explicitly" % (match.group(0), where))

        if item["wildcard"]:
            for arg in _function_args(text, "wildcard"):
                for pattern in _split_tokens(arg):
                    ext = os.path.splitext(pattern)[1]
                    generated_dir = pattern.split("/")[0] in (
                        "build", "dist", "out", "target") \
                        and "/" in pattern
                    if ext in GENERATED_EXTENSIONS or generated_dir:
                        add_once(
                            lineno, "warning",
                            "wildcard-generated-files",
                            "$(wildcard %s) is evaluated while make "
                            "reads the makefile, before any recipe "
                            "has run: on a clean tree it expands to "
                            "nothing, and on a dirty one it picks up "
                            "stale files from the last build -- list "
                            "the objects explicitly, or derive them "
                            "from the sources with patsubst"
                            % pattern)
                        break

        if item["shell"]:
            shell_args = _function_args(text, "shell")
            if item["context"] == "assignment" \
                    and item.get("op") == "!=":
                shell_args = shell_args or [text]
            if shell_args:
                mutating = any(_is_mutating(arg)
                               for arg in shell_args)
                severity = "warning" if mutating else "info"
                side = (" It also changes files, so even a dry run "
                        "or an unrelated target has side effects."
                        if mutating else "")
                if item["context"] == "recipe":
                    add_once(
                        lineno, severity, "shell-function-timing",
                        "$(shell ...) in a recipe is run by make "
                        "while expanding the line, including under "
                        "make -n, not by the shell when the line "
                        "executes -- write $$(...) for a shell "
                        "command substitution that runs in recipe "
                        "order." + side)
                elif item["context"] == "assignment" \
                        and item.get("flavor_after") == "recursive" \
                        and item.get("op") in ("=", "?=", "+="):
                    add_once(
                        lineno, severity, "shell-function-timing",
                        "$(shell ...) in a recursively-expanded "
                        "variable runs again every time the variable "
                        "is expanded, not once -- use := if it "
                        "should run once when the makefile is read, "
                        "or $$(...) in the recipe if it should run "
                        "when the recipe does." + side)
                else:
                    add_once(
                        lineno, severity, "shell-function-timing",
                        "$(shell ...) here runs while make reads the "
                        "makefile, on every invocation -- including "
                        "make -n, make clean and unrelated targets, "
                        "before any prerequisite is built." + side)

    # --- variable assignment history ------------------------------
    by_name = {}
    for record in assignments:
        by_name.setdefault(record["name"], []).append(record)

    for record in assignments:
        name = record["name"]
        if name.startswith(".") or record["op"] == "define":
            continue
        # Duplicate plain assignment: the earlier value is
        # silently discarded.
        if record["op"] in ("=", ":=", "::=") \
                and not record["conditional"] \
                and not record["override"]:
            previous = [r for r in by_name[name]
                        if r["line"] < record["line"]
                        and r["op"] in ("=", ":=", "::=")]
            if previous:
                prev = previous[-1]
                used_between = any(
                    name in _refs(line) for _ln, line, _d in logical
                    if prev["line"] < _ln < record["line"])
                included_between = any(
                    INCLUDE_RE.match(line)
                    for _ln, line, _d in logical
                    if prev["line"] < _ln < record["line"])
                if not prev["conditional"] \
                        and prev["value"] != record["value"] \
                        and not used_between \
                        and not included_between:
                    add(record["line"], "info",
                        "duplicate-variable-assignment",
                        "%s is assigned again here, discarding the "
                        "value from line %d entirely (nothing used "
                        "it in between) -- if appending was meant, "
                        "use +=; if replacing was meant, delete the "
                        "earlier assignment"
                        % (name, prev["line"]))
        # Expansion timing: = sees later values, := sees only
        # what is already defined.
        immediate = record["op"] in (":=", "::=", "!=") or (
            record["op"] == "+="
            and record["flavor_before"] == "simple")
        recursive = record["flavor_after"] == "recursive" \
            and record["op"] in ("=", "?=", "+=")
        if record["op"] == "?=" and record["flavor_before"]:
            recursive = False  # ignored assignment, flagged above
        for ref in record["refs"]:
            if ref == name or ref in BUILTIN_VARS:
                continue
            later = [r for r in by_name.get(ref, [])
                     if r["line"] > record["line"]
                     and r["op"] in ("=", ":=", "::=", "+=", "?=",
                                     "!=")]
            earlier = [r for r in by_name.get(ref, [])
                       if r["line"] < record["line"]]
            if immediate and later and not earlier \
                    and not record["include_before"]:
                add(record["line"], "info",
                    "variable-expansion-timing",
                    "%s is expanded right here (%s), but %s is only "
                    "assigned on line %d, so it expands to empty "
                    "and the later assignment does not help -- "
                    "move the %s assignment above this line, or "
                    "use = for late expansion"
                    % (name, record["op"], ref, later[0]["line"],
                       ref))
                break
            if recursive and later \
                    and not later[0]["conditional"]:
                add(record["line"], "info",
                    "variable-expansion-timing",
                    "%s uses %s, so %s is not expanded until it is "
                    "used, and it will pick up the value %s gets "
                    "on line %d, not the value it has here -- use "
                    ":= to freeze the current value"
                    % (name, record["op"], name, ref,
                       later[0]["line"]))
                break

    # --- targets ---------------------------------------------------
    for name, defs in targets.items():
        if name.startswith(".") or "%" in name or "$" in name:
            continue
        recipe_bodies = [body for d in defs
                         for _ln, body in d["recipe"]]
        if name in COMMON_PHONY and name not in phony \
                and not _creates_target(recipe_bodies, name):
            add(defs[0]["line"], "warning", "missing-phony",
                "'%s' is not declared .PHONY: if a file or "
                "directory named %s ever exists, make will call "
                "the target up to date and skip the recipe "
                "without a word -- add '.PHONY: %s'"
                % (name, name, name))
        if name in phony:
            ext = os.path.splitext(name)[1]
            has_work = any(d["recipe"] or d["prereqs"]
                           for d in defs)
            looks_like_file = "/" in name or ext in FILE_EXTENSIONS
            creates = name not in COMMON_PHONY and _creates_target(
                recipe_bodies, name)
            if has_work and (looks_like_file or creates):
                add(phony[name], "warning", "phony-file-target",
                    "'%s' is declared .PHONY but looks like a file "
                    "the recipe produces: phony targets are always "
                    "out of date, so this rebuilds on every run "
                    "and forces everything that depends on it to "
                    "rebuild too -- drop it from .PHONY"
                    % name)
        with_recipe = [d for d in defs if d["recipe"]]
        for prev, cur in zip(with_recipe, with_recipe[1:]):
            if prev["double_colon"] or cur["double_colon"] \
                    or prev["conditional"] or cur["conditional"]:
                continue
            add(cur["line"], "warning", "duplicate-target-recipe",
                "target '%s' already has a recipe on line %d: "
                "prerequisites from both rules are merged, but "
                "only this later recipe runs and the earlier one "
                "is silently ignored -- merge the rules, or use "
                ":: if both recipes should run"
                % (name, prev["line"]))

    for entry in target_defs:
        setup = [p for p in entry["prereqs"] if p in SETUP_PREREQS]
        if setup and len(entry["prereqs"]) > 1 \
                and not entry["name"].startswith("."):
            add(entry["line"], "info", "setup-prerequisite-order",
                "'%s' is listed as an ordinary prerequisite "
                "alongside others: serial make runs prerequisites "
                "left to right, but make -j may run them in any "
                "order, and a phony prerequisite also makes '%s' "
                "permanently out of date -- let the files that "
                "need it depend on it order-only instead, as in "
                "'%%.o: %%.c | %s'"
                % (setup[0], entry["name"], setup[0]))

    # --- recipes ---------------------------------------------------
    state_reported = set()
    seen_recipe_sets = set()
    delete_reported = False
    for entry in target_defs:
        lines = entry["recipe"]
        if not lines:
            continue
        key = tuple(ln for ln, _body in lines)
        if key in seen_recipe_sets:
            continue
        seen_recipe_sets.add(key)
        name = entry["name"]

        if not oneshell_global and name not in oneshell_targets:
            for idx, (lineno, body) in enumerate(lines[:-1]):
                if lineno in state_reported:
                    continue
                core = _strip_shell_comment(body).strip()
                core = core.lstrip("@-+").strip().rstrip(";").strip()
                if len(_segments(core)) != 1:
                    continue
                kind = None
                if re.match(r"^(cd|pushd|popd)(\s|$)", core):
                    kind = ("this cd only affects the shell running "
                            "this one line, which then exits: the "
                            "next recipe line starts back in the "
                            "original directory")
                elif re.match(r"^export\s+[A-Za-z_][A-Za-z0-9_]*"
                              r"(\s*=.*)?$", core):
                    kind = ("this export only reaches the shell "
                            "running this one line, which then "
                            "exits: the next recipe line never sees "
                            "the variable")
                elif re.match(r"^[A-Za-z_][A-Za-z0-9_]*="
                              r"(?:'[^']*'|\"[^\"]*\"|\S*)$", core):
                    kind = ("this shell assignment only lives in "
                            "the shell running this one line, which "
                            "then exits: the next recipe line sees "
                            "the variable as unset")
                elif re.match(r"^set\s+[-+][a-zA-Z]", core):
                    kind = ("this set only applies to the shell "
                            "running this one line: the next recipe "
                            "line runs in a fresh shell without it, "
                            "so it does not protect the rest of the "
                            "recipe")
                elif re.match(r"^(source|\.)\s+\S", core):
                    kind = ("sourcing this file only affects the "
                            "shell running this one line, which then "
                            "exits: nothing it defines reaches the "
                            "next recipe line")
                elif re.match(r"^(umask|alias\s+\w+=|unset\s|"
                              r"readonly\s+\w+=|trap\s)", core):
                    kind = ("this only affects the shell running "
                            "this one line, which then exits: the "
                            "next recipe line runs in a fresh shell "
                            "without it")
                if kind:
                    state_reported.add(lineno)
                    add(lineno, "warning", "recipe-state-not-shared",
                        "each recipe line runs in its own shell, so "
                        "%s -- join the lines with && or a trailing "
                        "backslash, or add .ONESHELL" % kind)

        if not delete_global and name not in delete_targets \
                and name not in phony \
                and not name.startswith("."):
            for lineno, body in lines:
                if delete_reported:
                    break
                if re.search(r"(?:>|>>|-o|--output=)[ ]*\$@"
                             r"(?:$|[\s;|&])", body) \
                        and "rm" not in body:
                    delete_reported = True
                    add(lineno, "info", "missing-delete-on-error",
                        "this recipe writes $@ directly and the "
                        "makefile has no .DELETE_ON_ERROR: if the "
                        "command fails halfway, the partial target "
                        "is left behind, newer than its "
                        "prerequisites, and the next make calls it "
                        "up to date -- add .DELETE_ON_ERROR")

    recipe_items = [item for item in check_items
                    if item["context"] == "recipe"]
    for item in recipe_items:
        lineno = item["line"]
        body = item["text"]
        core = _strip_shell_comment(body).strip()
        if not core or core.startswith("#"):
            continue
        segs = _segments(core.lstrip("@-+").strip())

        # cd x; cmd runs cmd even when the cd failed.
        seen_errexit = False
        for idx, (segment, sep) in enumerate(segs):
            command = _command_name(segment)
            if command == "set" and re.search(r"\s-[a-zA-Z]*e",
                                              segment):
                seen_errexit = True
            if command == "cd" and sep == ";" \
                    and idx + 1 < len(segs) and not seen_errexit:
                add_once(lineno, "warning", "cd-semicolon",
                         "'cd ...; ...' runs the rest of the line "
                         "even if the cd fails, in the original "
                         "directory -- use 'cd ... && ...' so a "
                         "failed cd stops the recipe")
                break

        for segment, _sep in segs:
            if _command_name(segment) in ("make", "gmake"):
                add_once(lineno, "info", "recursive-make-literal",
                         "this runs a literal 'make' instead of "
                         "$(MAKE), so command-line flags, variable "
                         "overrides and the parallel jobserver do "
                         "not reach the sub-make (make -n and -j "
                         "in particular) -- use $(MAKE)")
                break

        if not ignore_global:
            prefixes = re.match(r"^\s*([@+\-]+)", body)
            command = _command_name(segs[0][0]) if segs else ""
            important = command in IMPORTANT_COMMANDS or \
                command.startswith(("./", "../"))
            clean_like = any(t in ("clean", "distclean",
                                   "mostlyclean")
                             for t in item["targets"])
            ignored = False
            if prefixes and "-" in prefixes.group(1) \
                    and important and not clean_like:
                ignored = True
            for idx, (segment, sep) in enumerate(segs[:-1]):
                seg_command = _command_name(segment)
                if sep == "||" and segs[idx + 1][0] in ("true", ":") \
                        and (seg_command in IMPORTANT_COMMANDS
                             or seg_command.startswith(("./", "../"))):
                    ignored = True
            if ignored:
                add_once(lineno, "warning", "ignored-recipe-failure",
                         "this recipe line is allowed to fail "
                         "without stopping the build, so a broken "
                         "compile or test run still exits green "
                         "and leaves whatever stale target was "
                         "already there -- drop the '-' prefix / "
                         "'|| true' unless the failure really is "
                         "harmless")

    findings.sort(key=lambda f: (f.line, SEVERITY_RANK[f.severity],
                                 f.code))
    return findings


def scan_file(path):
    """Read and scan one file. Raises OSError if unreadable."""
    with open(path, "rb") as fh:
        raw = fh.read()
    return scan_text(raw.decode("utf-8", errors="replace"),
                     filename=path)


MAKEFILE_NAMES = {"Makefile", "makefile", "GNUmakefile"}


def _collect_paths(paths):
    """Expand directories to their Makefiles and *.mk files,
    recursively."""
    files = []
    errors = []
    for path in paths:
        if path == "-":
            files.append(path)
        elif os.path.isdir(path):
            found = []
            for root, dirs, names in os.walk(path):
                dirs.sort()
                for name in sorted(names):
                    if name in MAKEFILE_NAMES \
                            or name.endswith(".mk"):
                        found.append(os.path.join(root, name))
            if not found:
                errors.append("makefile-traps: no Makefile, "
                              "makefile, GNUmakefile or *.mk files "
                              "under %s" % path)
            files.extend(found)
        elif os.path.isfile(path):
            files.append(path)
        else:
            errors.append("makefile-traps: %s: no such file or "
                          "directory" % path)
    return files, errors


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="makefile-traps",
        description="Scan Makefiles for the mistakes that don't "
                    "error, they just do something else: a clean "
                    "target shadowed by a directory, $1 eaten by "
                    "make before awk sees it, a cd that only "
                    "affects a shell that immediately exits. Exit "
                    "code: 0 clean (info findings don't count), 1 "
                    "findings, 2 usage problems or unreadable "
                    "files.")
    parser.add_argument("paths", nargs="*", metavar="PATH",
                        help="Makefiles to scan; a directory is "
                             "scanned recursively for Makefile, "
                             "makefile, GNUmakefile and *.mk, and "
                             "- reads standard input")
    parser.add_argument("--format", choices=("text", "json"),
                        default="text", help="output format")
    parser.add_argument("--version", action="version",
                        version="makefile-traps " + __version__)
    args = parser.parse_args(argv)
    if not args.paths:
        parser.error("give at least one Makefile, directory, or - "
                     "for stdin")

    files, errors = _collect_paths(args.paths)
    for message in errors:
        print(message, file=sys.stderr)

    all_findings = []
    scanned = 0
    unreadable = bool(errors)
    for path in files:
        try:
            if path == "-":
                found = scan_text(sys.stdin.read(),
                                  filename="<stdin>")
            else:
                found = scan_file(path)
        except OSError as exc:
            print("makefile-traps: %s: %s"
                  % (path, exc.strerror or exc), file=sys.stderr)
            unreadable = True
            continue
        scanned += 1
        all_findings.extend(found)

    counts = {"error": 0, "warning": 0, "info": 0}
    for finding in all_findings:
        counts[finding.severity] += 1

    if args.format == "json":
        print(json.dumps({
            "files": scanned,
            "findings": [f.as_dict() for f in all_findings],
            "summary": counts,
        }, indent=2))
    else:
        for finding in all_findings:
            print(finding)
        print("makefile-traps: %d file(s), %d error(s), "
              "%d warning(s), %d info"
              % (scanned, counts["error"], counts["warning"],
                 counts["info"]))

    if unreadable:
        return 2
    if counts["error"] or counts["warning"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
