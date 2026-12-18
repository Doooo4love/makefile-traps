# makefile-traps

`make clean` printed "clean is up to date" and exited 0. There was a
directory named `clean` in the repo root, left over from some
experiment, and as far as make was concerned the target was a file
that already existed and had no prerequisites to be newer than it.
The build artifacts stayed. CI stayed green. The next person to
check out the tree got a "clean" build that was nothing of the sort.

That class of bug is what this tool is for. Makefiles rarely fail
where you think they fail. `awk '{print $1}'` prints whole lines
because make ate the `$1` before the shell saw it, quotes
notwithstanding. A `cd` on its own recipe line changes directory for
a shell that immediately exits. `COLOR = #ff8800` sets COLOR to
nothing. `OBJS := $(wildcard *.o)` is empty on a clean tree and full
of last week's leftovers on a dirty one. None of these error when
you write them. They just do something else.

makefile-traps scans Makefiles for those traps and explains, in
plain English, what will actually happen, with a stable rule id you
can grep for. Point it at files, a directory, or stdin.
Standard-library Python 3.9+, no dependencies, and it never runs
make or executes anything in the files it scans.

It is a focused trap-finder, not a linter. If you want a broader
Makefile linter, use [checkmake](https://github.com/mrtazz/checkmake)
-- this tool is not a replacement for it. What makefile-traps tries
to do is explain a short list of silent-failure traps in words, for
people who don't yet know why the build did that.

It's not on PyPI. Install it from GitHub:

```bash
pip install git+https://github.com/Doooo4love/makefile-traps
makefile-traps Makefile
```

Or clone it and run from the checkout:

```bash
git clone https://github.com/Doooo4love/makefile-traps
cd makefile-traps
python3 -m makefile_traps Makefile
```

## What it looks like

There's a deliberately awful Makefile in `examples/Makefile.bad`
(named that way so nothing picks it up as a real Makefile), and a
clean one in `examples/Makefile.good`. Checking the bad one (output
trimmed) gives:

```console
$ makefile-traps examples/Makefile.bad
examples/Makefile.bad:5: info variable-expansion-timing: CFLAGS is expanded right here (:=), but DEBUG is only assigned on line 6, so it expands to empty and the later assignment does not help -- move the DEBUG assignment above this line, or use = for late expansion
examples/Makefile.bad:7: warning hash-in-value: this looks like a hex color, but '#' starts a comment for make, so the value is empty -- escape it as \#ff8800
examples/Makefile.bad:8: warning wildcard-generated-files: $(wildcard *.o) is evaluated while make reads the makefile, before any recipe has run: on a clean tree it expands to nothing, and on a dirty one it picks up stale files from the last build -- list the objects explicitly, or derive them from the sources with patsubst
examples/Makefile.bad:14: error recursive-self-reference: SELF refers to itself with =, so expanding it never terminates: make stops with "Recursive variable 'SELF' references itself" -- use := to capture the old value, or += on a simply-expanded variable
examples/Makefile.bad:28: warning recipe-state-not-shared: each recipe line runs in its own shell, so this cd only affects the shell running this one line, which then exits: the next recipe line starts back in the original directory -- join the lines with && or a trailing backslash, or add .ONESHELL
examples/Makefile.bad:30: warning shell-dollar-escape: $HOME is not a make variable reference: make expands $H (its one-letter variable H) and leaves "OME" as literal text, before the shell sees it -- write $$HOME for the shell variable, or $(HOME) for the make one
examples/Makefile.bad:34: error spaces-not-tab: recipe lines must start with a tab, not spaces: make reads this as a new statement and stops with "missing separator" (editors that expand tabs cause this silently) -- indent with a real tab, or set .RECIPEPREFIX
...
makefile-traps: 1 file(s), 2 error(s), 12 warning(s), 6 info
```

## Usage

```bash
makefile-traps Makefile                # one Makefile
makefile-traps Makefile rules.mk       # several
makefile-traps .                       # a directory, recursively
makefile-traps - < Makefile            # stdin
makefile-traps --format json Makefile  # machine-readable findings
```

A directory is scanned recursively for `Makefile`, `makefile`,
`GNUmakefile` and `*.mk` files. Anything else has to be named
explicitly, which is also how you check a file like
`examples/Makefile.bad`.

Findings print as `file:line: severity rule-id: explanation`,
followed by a one-line summary. Exit codes: 0 if everything is
clean (info findings don't count), 1 if any warning or error trap
was found, 2 for usage problems and unreadable files. That makes it
easy to drop into CI or a pre-commit hook.

A few make features are understood rather than flagged:
`.RECIPEPREFIX` changes what counts as a recipe line, `.ONESHELL`
suppresses the per-line-shell rules, `define` bodies are treated as
literal text, and target-specific variables (`app: CFLAGS = -g`)
are not mistaken for rules or global assignments.

## What it checks

| Rule | Severity | What it catches |
| --- | --- | --- |
| `spaces-not-tab` | error | A recipe line indented with spaces instead of a tab: make reads it as a new statement and stops with "missing separator" |
| `recursive-self-reference` | error | `X = $(X) -x` (or `+=` on a recursive variable): expanding X never terminates. `X := $(X) -x` is fine and not flagged |
| `missing-phony` | warning | `clean`, `test`, `all`, `install` and friends not declared `.PHONY`: a file or directory with that name makes make skip the recipe as "up to date" (targets whose recipe creates the file, and names like `build` that are often real directories, are not flagged) |
| `phony-file-target` | warning | A file-looking target (`app.o`, `build/app`, or one whose recipe writes `$@`) declared `.PHONY`: it rebuilds on every run and forces its dependents to rebuild too |
| `duplicate-target-recipe` | warning | The same target defined twice with recipes: prerequisites merge, but only the later recipe runs (`::` double-colon rules and conditional alternatives are not flagged) |
| `conditional-assignment-ignored` | warning | `PREFIX ?= ...` after PREFIX was already set in the file, even to an empty value: the `?=` does nothing |
| `shell-dollar-escape` | warning | `$1`, `$NF`, `$HOME` where the shell needed `$$`: make expands `$1` as its variable "1" and `$HOME` as `$(H)OME`, before the shell and its quotes get a say |
| `hash-in-value` | warning | An unescaped `#` glued to a value, inside quotes, or as a hex color (`COLOR = #ff8800`): make starts a comment there and discards the rest. `value # comment` is fine |
| `trailing-backslash-space` | warning | A continuation backslash followed by trailing whitespace: the line is not continued, and the next line is read as a separate statement |
| `recipe-state-not-shared` | warning | `cd`, `export`, a shell assignment, `set -e`, `source` and friends alone on a recipe line: each line is its own shell, so none of it reaches the next line (suppressed by `.ONESHELL`) |
| `cd-semicolon` | warning | `cd build; ./run.sh`: the rest of the line runs even if the cd fails, in the original directory. `cd build && ./run.sh` is the fix |
| `wildcard-generated-files` | warning | `$(wildcard *.o)` in a `:=` assignment or prerequisite list: evaluated while the makefile is read, before anything is built, so it sees a clean tree or stale leftovers. `$(wildcard src/*.c)` is fine |
| `automatic-variable-outside-recipe` | warning | `$@`, `$<`, `$^` in a `:=` assignment or prerequisite list, where they expand to empty; they only have values inside a recipe. In a recursive `=` variable meant for a recipe they are fine |
| `ignored-recipe-failure` | warning | A `-` recipe prefix or trailing `\|\| true` on a compiler, linker, sub-make or test command: the failure is swallowed and the build stays green (`-rm`, `grep ... \|\| true` and friends are not flagged) |
| `duplicate-variable-assignment` | info | A plain `=`/`:=` reassignment that discards the earlier value, with nothing using it in between: append with `+=` or delete the dead assignment |
| `variable-expansion-timing` | info | The `=` vs `:=` ordering traps: `CFLAGS := $(DEBUG)` before DEBUG is assigned expands to empty forever, while `CFLAGS = $(DEBUG)` picks up whatever DEBUG becomes later. Covers `+=`, which expands immediately on a `:=` variable and late on a `=` one |
| `shell-function-timing` | info | `$(shell ...)` timing: in a `:=` assignment or prerequisite list it runs while the makefile is read, on every invocation including `make -n` and `make clean`; in a `=` variable it runs on every expansion; in a recipe it runs during expansion, including under `make -n`. A warning instead when the command changes files |
| `missing-delete-on-error` | info | A recipe writing `$@` directly with no `.DELETE_ON_ERROR`: a failed command leaves a partial target that the next make calls up to date |
| `recursive-make-literal` | info | A literal `make` in a recipe instead of `$(MAKE)`: flags, variable overrides and the parallel jobserver don't reach the sub-make |
| `setup-prerequisite-order` | info | `app: dirs main.o`: serial make runs prerequisites left to right, `make -j` may not, and a phony prerequisite makes the target permanently out of date. The files that need the directory should depend on it order-only (`%.o: %.c \| dirs`) |

## Limitations

Honest ones, so you know where the edges are:

- It is not a GNU make parser. It scans logical lines and tracks
  assignments, flavors, targets, prerequisites, `.PHONY` and recipe
  lines, which keeps false positives low on ordinary Makefiles, but
  exotic constructs -- `$(eval ...)` generating rules, computed
  variable or target names like `$(BIN):`, rules built by
  `$(foreach ...)` -- are skipped or approximated rather than
  understood.
- Included files are not followed. A variable set, a target defined
  or a `.PHONY` declared in an included `.mk` file is invisible
  unless you scan that file too, which can mean a missed trap or,
  occasionally, a finding about something the include already
  handled.
- Conditionals are approximated. Duplicate-assignment and
  duplicate-recipe checks stay quiet inside `ifeq` branches, but
  variable flavor tracking does not try to work out which branch
  make will actually take.
- Only direct self-reference is caught for recursive variables.
  An indirect cycle (`A = $(B)`, `B = $(A)`) will still stop make,
  but this tool won't warn you first.
- It can't know what the environment or command line will supply,
  so expansion-timing findings only fire when the other assignment
  is right there in the same file. Likewise the `.PHONY` list is
  deliberately conservative: `build`, `docs` and `release` are
  often real directories, so they are never flagged, even when
  they are verbs in your Makefile.
- GNU make is assumed. BSD make and nmake have different rules,
  different automatic variables and different traps; findings on
  those files may not apply.

## Development

```bash
python3 -m unittest discover -s tests -v
```

MIT licensed.
