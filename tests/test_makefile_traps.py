import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from makefile_traps import main, scan_file, scan_text  # noqa: E402

CLEAN = """.DELETE_ON_ERROR:

CC := cc
CFLAGS := -O2 -Wall
OBJS := main.o util.o

.PHONY: all clean test
all: app

app: $(OBJS)
\t$(CC) $(OBJS) -o $@

%.o: %.c
\t$(CC) $(CFLAGS) -c $< -o $@

test: app
\t./app --self-test

clean:
\trm -f app $(OBJS)
"""


def codes(source):
    return [f.code for f in scan_text(source)]


def run_cli(argv, stdin_text=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        if stdin_text is None:
            rc = main(argv)
        else:
            with mock.patch.object(sys, "stdin",
                                   io.StringIO(stdin_text)):
                rc = main(argv)
    return rc, out.getvalue(), err.getvalue()


class SpacesNotTab(unittest.TestCase):
    def test_spaces_flagged(self):
        self.assertIn("spaces-not-tab",
                      codes("clean:\n    rm -f app\n"))

    def test_tab_ok(self):
        self.assertNotIn("spaces-not-tab",
                         codes(".PHONY: clean\nclean:\n\trm -f app\n"))

    def test_unknown_command_with_spaces_flagged(self):
        self.assertIn("spaces-not-tab",
                      codes("all:\n    frobnicate --all\n"))

    def test_indented_assignment_ok(self):
        src = "all:\nifeq (1,1)\n  VAR = y\nendif\n\techo $(VAR)\n"
        self.assertNotIn("spaces-not-tab", codes(src))

    def test_indented_rule_ok(self):
        src = "all: app\n  clean:\n\trm -f app\n"
        self.assertNotIn("spaces-not-tab", codes(src))

    def test_recipeprefix_ok(self):
        src = ".RECIPEPREFIX = >\n.PHONY: all\nall:\n>echo hi\n"
        self.assertNotIn("spaces-not-tab", codes(src))

    def test_spaces_command_with_colon_flagged(self):
        self.assertIn("spaces-not-tab",
                      codes("all:\n    echo http://example.com\n"))


class MissingPhony(unittest.TestCase):
    def test_clean_flagged(self):
        self.assertIn("missing-phony", codes("clean:\n\trm -f app\n"))

    def test_declared_phony_ok(self):
        src = ".PHONY: clean\nclean:\n\trm -f app\n"
        self.assertNotIn("missing-phony", codes(src))

    def test_phony_declared_after_target_ok(self):
        src = "clean:\n\trm -f app\n.PHONY: clean\n"
        self.assertNotIn("missing-phony", codes(src))

    def test_all_with_only_prereqs_flagged(self):
        self.assertIn("missing-phony", codes("all: app\n"))

    def test_build_directory_not_flagged(self):
        src = "build:\n\tmkdir -p build\n"
        self.assertNotIn("missing-phony", codes(src))

    def test_target_that_creates_itself_ok(self):
        src = "clean:\n\tcc -o $@ clean.c\n"
        self.assertNotIn("missing-phony", codes(src))

    def test_install_flagged(self):
        src = "install: app\n\tcp app /usr/local/bin/\n"
        self.assertIn("missing-phony", codes(src))


class PhonyFileTarget(unittest.TestCase):
    def test_object_file_flagged(self):
        src = ".PHONY: app.o\napp.o: app.c\n\tcc -c app.c -o $@\n"
        self.assertIn("phony-file-target", codes(src))

    def test_clean_phony_ok(self):
        src = ".PHONY: clean\nclean:\n\trm -f app\n"
        self.assertNotIn("phony-file-target", codes(src))

    def test_path_flagged(self):
        src = ".PHONY: build/app\nbuild/app: main.o\n\tcc -o $@ main.o\n"
        self.assertIn("phony-file-target", codes(src))

    def test_binary_created_by_recipe_flagged(self):
        src = ".PHONY: app\napp: main.o\n\tcc -o $@ main.o\n"
        self.assertIn("phony-file-target", codes(src))

    def test_test_log_redirect_ok(self):
        src = ".PHONY: test\ntest:\n\t./run-tests > $@\n"
        self.assertNotIn("phony-file-target", codes(src))

    def test_phony_without_definition_ok(self):
        self.assertNotIn("phony-file-target",
                         codes(".PHONY: app.o\n"))


class DuplicateTargetRecipe(unittest.TestCase):
    def test_second_recipe_flagged(self):
        src = "all:\n\techo first\nall:\n\techo second\n"
        self.assertIn("duplicate-target-recipe", codes(src))

    def test_second_rule_without_recipe_ok(self):
        src = "all: dep\n\techo all\nall: dep2\n"
        self.assertNotIn("duplicate-target-recipe", codes(src))

    def test_double_colon_ok(self):
        src = "all::\n\techo first\nall::\n\techo second\n"
        self.assertNotIn("duplicate-target-recipe", codes(src))

    def test_pattern_rules_ok(self):
        src = "%.o: %.c\n\tcc -c $<\n%.o: %.cpp\n\tc++ -c $<\n"
        self.assertNotIn("duplicate-target-recipe", codes(src))

    def test_conditional_alternatives_ok(self):
        src = ("ifeq (1,1)\nall:\n\techo a\nelse\nall:\n"
               "\techo b\nendif\n")
        self.assertNotIn("duplicate-target-recipe", codes(src))


class RecursiveSelfReference(unittest.TestCase):
    def test_recursive_self_flagged(self):
        self.assertIn("recursive-self-reference",
                      codes("X = $(X) -x\n"))

    def test_simple_self_ok(self):
        self.assertNotIn("recursive-self-reference",
                         codes("X := $(X) -x\n"))

    def test_append_to_recursive_self_flagged(self):
        self.assertIn("recursive-self-reference",
                      codes("X = a\nX += $(X) b\n"))

    def test_append_to_simple_self_ok(self):
        self.assertNotIn("recursive-self-reference",
                         codes("X := a\nX += $(X) b\n"))

    def test_conditional_self_flagged(self):
        self.assertIn("recursive-self-reference",
                      codes("X ?= $(X) -x\n"))

    def test_other_variable_ok(self):
        self.assertNotIn("recursive-self-reference",
                         codes("Y = a\nX = $(Y) -x\n"))


class ConditionalAssignmentIgnored(unittest.TestCase):
    def test_after_assignment_flagged(self):
        self.assertIn("conditional-assignment-ignored",
                      codes("PREFIX = /usr\nPREFIX ?= /opt\n"))

    def test_after_empty_assignment_flagged(self):
        self.assertIn("conditional-assignment-ignored",
                      codes("PREFIX =\nPREFIX ?= /opt\n"))

    def test_first_conditional_ok(self):
        self.assertNotIn("conditional-assignment-ignored",
                         codes("PREFIX ?= /opt\n"))

    def test_second_conditional_flagged(self):
        self.assertIn("conditional-assignment-ignored",
                      codes("PREFIX ?= /usr\nPREFIX ?= /opt\n"))

    def test_conditional_first_assignment_ok(self):
        src = "ifeq (1,1)\nPREFIX = /usr\nendif\nPREFIX ?= /opt\n"
        self.assertNotIn("conditional-assignment-ignored",
                         codes(src))


class DuplicateVariableAssignment(unittest.TestCase):
    def test_plain_reassignment_flagged(self):
        self.assertIn("duplicate-variable-assignment",
                      codes("FLAGS = -Wall\nFLAGS = -Wextra\n"))

    def test_used_in_between_ok(self):
        src = "FLAGS = -Wall\nall: $(FLAGS)\nFLAGS = -Wextra\n"
        self.assertNotIn("duplicate-variable-assignment", codes(src))

    def test_append_ok(self):
        self.assertNotIn("duplicate-variable-assignment",
                         codes("FLAGS = -Wall\nFLAGS += -Wextra\n"))

    def test_conditional_reassignment_ok(self):
        src = "FLAGS = -Wall\nifeq (1,1)\nFLAGS = -Wextra\nendif\n"
        self.assertNotIn("duplicate-variable-assignment", codes(src))

    def test_override_ok(self):
        src = "FLAGS = -Wall\noverride FLAGS = -Wextra\n"
        self.assertNotIn("duplicate-variable-assignment", codes(src))

    def test_same_value_ok(self):
        self.assertNotIn("duplicate-variable-assignment",
                         codes("FLAGS = -Wall\nFLAGS = -Wall\n"))

    def test_include_in_between_ok(self):
        src = "FLAGS = -Wall\ninclude config.mk\nFLAGS = -Wextra\n"
        self.assertNotIn("duplicate-variable-assignment", codes(src))


class VariableExpansionTiming(unittest.TestCase):
    def test_simple_before_definition_flagged(self):
        src = "CFLAGS := $(DEBUG) -O2\nDEBUG = -g\n"
        self.assertIn("variable-expansion-timing", codes(src))

    def test_simple_after_definition_ok(self):
        src = "DEBUG = -g\nCFLAGS := $(DEBUG) -O2\n"
        self.assertNotIn("variable-expansion-timing", codes(src))

    def test_recursive_picks_up_later_value(self):
        src = "CFLAGS = $(DEBUG) -O2\nDEBUG = -g\n"
        self.assertIn("variable-expansion-timing", codes(src))

    def test_append_recursive_later_value(self):
        src = "FLAGS = -Wall\nFLAGS += $(EXTRA)\nEXTRA = -g\n"
        self.assertIn("variable-expansion-timing", codes(src))

    def test_append_simple_before_definition(self):
        src = "FLAGS := -Wall\nFLAGS += $(EXTRA)\nEXTRA = -g\n"
        self.assertIn("variable-expansion-timing", codes(src))

    def test_recursive_conditional_later_ok(self):
        src = ("CFLAGS = $(DEBUG) -O2\nifeq (1,1)\n"
               "DEBUG = -g\nendif\n")
        self.assertNotIn("variable-expansion-timing", codes(src))

    def test_builtin_reference_ok(self):
        self.assertNotIn("variable-expansion-timing",
                         codes("HOME_DIR := $(HOME)/app\n"))

    def test_never_defined_reference_ok(self):
        self.assertNotIn("variable-expansion-timing",
                         codes("CFLAGS := $(EXTRA_CFLAGS) -O2\n"))


class ShellDollarEscape(unittest.TestCase):
    def test_awk_field_flagged(self):
        src = "all:\n\tawk '{print $1}' data.txt\n"
        self.assertIn("shell-dollar-escape", codes(src))

    def test_escaped_awk_field_ok(self):
        src = "all:\n\tawk '{print $$1}' data.txt\n"
        self.assertNotIn("shell-dollar-escape", codes(src))

    def test_shell_home_flagged(self):
        self.assertIn("shell-dollar-escape",
                      codes("all:\n\techo $HOME\n"))

    def test_escaped_home_ok(self):
        self.assertNotIn("shell-dollar-escape",
                         codes("all:\n\techo $$HOME\n"))

    def test_make_home_ok(self):
        self.assertNotIn("shell-dollar-escape",
                         codes("all:\n\techo $(HOME)\n"))

    def test_automatic_variables_ok(self):
        src = "app: main.o\n\tcc $^ -o $@\n"
        self.assertNotIn("shell-dollar-escape", codes(src))

    def test_single_letter_make_variable_ok(self):
        src = "x = hello\nall:\n\techo $x\n"
        self.assertNotIn("shell-dollar-escape", codes(src))

    def test_single_letter_undefined_flagged(self):
        self.assertIn("shell-dollar-escape",
                      codes("all:\n\tfor f in a b; do echo $f; done\n"))

    def test_awk_nf_flagged(self):
        self.assertIn("shell-dollar-escape",
                      codes("all:\n\tawk '{print $NF}' data.txt\n"))

    def test_dollar_amount_in_value_flagged(self):
        self.assertIn("shell-dollar-escape", codes("PRICE = $5\n"))


class HashInValue(unittest.TestCase):
    def test_hex_color_flagged(self):
        self.assertIn("hash-in-value", codes("COLOR = #ff8800\n"))

    def test_quoted_hash_flagged(self):
        self.assertIn("hash-in-value",
                      codes('MSG = "hello # world"\n'))

    def test_glued_hash_flagged(self):
        self.assertIn("hash-in-value", codes("TAG = release#2\n"))

    def test_plain_comment_ok(self):
        self.assertNotIn("hash-in-value",
                         codes("COLOR = red # the brand color\n"))

    def test_escaped_hash_ok(self):
        self.assertNotIn("hash-in-value", codes("COLOR = \\#ff8800\n"))

    def test_hash_in_prerequisite_flagged(self):
        self.assertIn("hash-in-value", codes("all: file#1 other\n"))


class TrailingBackslashSpace(unittest.TestCase):
    def test_assignment_flagged(self):
        self.assertIn("trailing-backslash-space",
                      codes("OBJS = main.o \\ \n util.o\n"))

    def test_recipe_flagged(self):
        src = "all:\n\techo hello \\ \n\techo world\n"
        self.assertIn("trailing-backslash-space", codes(src))

    def test_proper_continuation_ok(self):
        src = "OBJS = main.o \\\n util.o\n"
        self.assertNotIn("trailing-backslash-space", codes(src))

    def test_comment_ok(self):
        src = "# a comment ending in backslash-space \\ \nall: app\n"
        self.assertNotIn("trailing-backslash-space", codes(src))


class RecipeStateNotShared(unittest.TestCase):
    def test_cd_alone_flagged(self):
        src = "deploy:\n\tcd build\n\t./run.sh\n"
        self.assertIn("recipe-state-not-shared", codes(src))

    def test_export_alone_flagged(self):
        src = "deploy:\n\texport TOKEN=secret\n\t./run.sh\n"
        self.assertIn("recipe-state-not-shared", codes(src))

    def test_shell_assignment_alone_flagged(self):
        src = "deploy:\n\tTOKEN=secret\n\t./run.sh\n"
        self.assertIn("recipe-state-not-shared", codes(src))

    def test_set_e_alone_flagged(self):
        src = "deploy:\n\tset -e\n\t./run.sh\n"
        self.assertIn("recipe-state-not-shared", codes(src))

    def test_source_alone_flagged(self):
        src = "deploy:\n\tsource ./env.sh\n\t./run.sh\n"
        self.assertIn("recipe-state-not-shared", codes(src))

    def test_cd_and_command_ok(self):
        src = "deploy:\n\tcd build && ./run.sh\n"
        self.assertNotIn("recipe-state-not-shared", codes(src))

    def test_cd_on_last_line_ok(self):
        src = "deploy:\n\t./run.sh\n\tcd build\n"
        self.assertNotIn("recipe-state-not-shared", codes(src))

    def test_oneshell_ok(self):
        src = ".ONESHELL:\ndeploy:\n\tcd build\n\t./run.sh\n"
        self.assertNotIn("recipe-state-not-shared", codes(src))

    def test_export_with_command_ok(self):
        src = "deploy:\n\texport TOKEN=secret; ./run.sh\n"
        self.assertNotIn("recipe-state-not-shared", codes(src))

    def test_continuation_joins_shell_ok(self):
        src = "deploy:\n\tcd build \\\n\t&& ./run.sh\n"
        self.assertNotIn("recipe-state-not-shared", codes(src))


class CdSemicolon(unittest.TestCase):
    def test_cd_semicolon_flagged(self):
        src = "deploy:\n\tcd build; ./run.sh\n"
        self.assertIn("cd-semicolon", codes(src))

    def test_cd_and_ok(self):
        src = "deploy:\n\tcd build && ./run.sh\n"
        self.assertNotIn("cd-semicolon", codes(src))

    def test_set_e_first_ok(self):
        src = "deploy:\n\tset -e; cd build; ./run.sh\n"
        self.assertNotIn("cd-semicolon", codes(src))

    def test_cd_or_exit_ok(self):
        src = "deploy:\n\tcd build || exit 1; ./run.sh\n"
        self.assertNotIn("cd-semicolon", codes(src))


class ShellFunctionTiming(unittest.TestCase):
    def test_simple_assignment_info(self):
        found = scan_text("STAMP := $(shell date +%s)\n")
        self.assertEqual([f.code for f in found],
                         ["shell-function-timing"])
        self.assertEqual(found[0].severity, "info")

    def test_mutating_parse_time_warning(self):
        found = scan_text("X := $(shell mkdir -p build)\n")
        self.assertEqual(found[0].code, "shell-function-timing")
        self.assertEqual(found[0].severity, "warning")

    def test_recipe_shell_info(self):
        src = ".PHONY: all\nall:\n\techo $(shell date)\n"
        self.assertIn("shell-function-timing", codes(src))

    def test_recursive_assignment_flagged(self):
        self.assertIn("shell-function-timing",
                      codes("STAMP = $(shell date +%s)\n"))

    def test_shell_assignment_flagged(self):
        self.assertIn("shell-function-timing",
                      codes("STAMP != date +%s\n"))

    def test_escaped_command_substitution_ok(self):
        src = ".PHONY: all\nall:\n\techo $$(date)\n"
        self.assertNotIn("shell-function-timing", codes(src))


class WildcardGeneratedFiles(unittest.TestCase):
    def test_object_wildcard_flagged(self):
        self.assertIn("wildcard-generated-files",
                      codes("OBJS := $(wildcard *.o)\n"))

    def test_source_wildcard_ok(self):
        self.assertNotIn("wildcard-generated-files",
                         codes("SRCS := $(wildcard src/*.c)\n"))

    def test_object_wildcard_in_prereqs_flagged(self):
        self.assertIn("wildcard-generated-files",
                      codes("app: $(wildcard *.o)\n\tcc -o $@ $^\n"))

    def test_recursive_wildcard_ok(self):
        self.assertNotIn("wildcard-generated-files",
                         codes("OBJS = $(wildcard *.o)\n"))

    def test_build_dir_wildcard_flagged(self):
        self.assertIn("wildcard-generated-files",
                      codes("FILES := $(wildcard build/*)\n"))


class AutomaticVariableOutsideRecipe(unittest.TestCase):
    def test_simple_assignment_flagged(self):
        self.assertIn("automatic-variable-outside-recipe",
                      codes("OUT := $@.o\n"))

    def test_recursive_assignment_ok(self):
        self.assertNotIn("automatic-variable-outside-recipe",
                         codes("CMD = cc -o $@ $<\n"))

    def test_prerequisite_flagged(self):
        self.assertIn("automatic-variable-outside-recipe",
                      codes("all: $@.d\n"))

    def test_recipe_ok(self):
        src = "app: main.o\n\tcc $< -o $@\n"
        self.assertNotIn("automatic-variable-outside-recipe",
                         codes(src))

    def test_directory_form_flagged(self):
        self.assertIn("automatic-variable-outside-recipe",
                      codes("OUT := $(@D)/app\n"))


class MissingDeleteOnError(unittest.TestCase):
    def test_compiler_output_flagged(self):
        src = "app: main.o\n\tcc main.o -o $@\n"
        self.assertIn("missing-delete-on-error", codes(src))

    def test_declared_ok(self):
        src = ".DELETE_ON_ERROR:\napp: main.o\n\tcc main.o -o $@\n"
        self.assertNotIn("missing-delete-on-error", codes(src))

    def test_redirect_flagged(self):
        src = "report.txt: data.csv\n\t./gen data.csv > $@\n"
        self.assertIn("missing-delete-on-error", codes(src))

    def test_phony_redirect_ok(self):
        src = ".PHONY: test\ntest:\n\t./run-tests > $@\n"
        self.assertNotIn("missing-delete-on-error", codes(src))


class RecursiveMakeLiteral(unittest.TestCase):
    def test_literal_make_flagged(self):
        src = ".PHONY: all\nall:\n\tmake -C plugins\n"
        self.assertIn("recursive-make-literal", codes(src))

    def test_dollar_make_ok(self):
        src = ".PHONY: all\nall:\n\t$(MAKE) -C plugins\n"
        self.assertNotIn("recursive-make-literal", codes(src))

    def test_echo_make_ok(self):
        src = ".PHONY: all\nall:\n\techo make sure it works\n"
        self.assertNotIn("recursive-make-literal", codes(src))

    def test_cd_and_make_flagged(self):
        src = ".PHONY: all\nall:\n\tcd plugins && make\n"
        self.assertIn("recursive-make-literal", codes(src))


class IgnoredRecipeFailure(unittest.TestCase):
    def test_dash_compiler_flagged(self):
        src = "app: main.c\n\t-cc -o app main.c\n"
        self.assertIn("ignored-recipe-failure", codes(src))

    def test_dash_rm_ok(self):
        src = ".PHONY: clean\nclean:\n\t-rm -f app\n"
        self.assertNotIn("ignored-recipe-failure", codes(src))

    def test_or_true_tests_flagged(self):
        src = ".PHONY: test\ntest:\n\tpytest || true\n"
        self.assertIn("ignored-recipe-failure", codes(src))

    def test_or_true_grep_ok(self):
        src = ".PHONY: all\nall:\n\tgrep -q pattern file || true\n"
        self.assertNotIn("ignored-recipe-failure", codes(src))

    def test_dash_script_flagged(self):
        src = ".PHONY: test\ntest:\n\t-./run-tests\n"
        self.assertIn("ignored-recipe-failure", codes(src))


class SetupPrerequisiteOrder(unittest.TestCase):
    def test_dirs_alongside_objects_flagged(self):
        src = "app: dirs main.o\n\tcc -o $@ main.o\n"
        self.assertIn("setup-prerequisite-order", codes(src))

    def test_order_only_ok(self):
        src = "app: main.o | dirs\n\tcc -o $@ main.o\n"
        self.assertNotIn("setup-prerequisite-order", codes(src))

    def test_dirs_alone_ok(self):
        src = "app: dirs\n\tcc -o $@ main.o\n"
        self.assertNotIn("setup-prerequisite-order", codes(src))


class WholeFile(unittest.TestCase):
    def test_clean_makefile_has_no_findings(self):
        self.assertEqual(scan_text(CLEAN), [])

    def test_define_body_ignored(self):
        src = ("define SCRIPT\n"
               "echo $1 and # not a comment\n"
               "endef\n"
               ".PHONY: all\n"
               "all:\n"
               "\techo $(SCRIPT)\n")
        self.assertEqual(codes(src), [])

    def test_target_specific_variable_ok(self):
        src = ("app: CFLAGS = -g\n"
               "app: main.o\n"
               "\tcc $(CFLAGS) -o app main.o\n")
        self.assertEqual(codes(src), [])

    def test_findings_sorted_by_line(self):
        src = "clean:\n    rm -f app\nX = $(X)\n"
        lines = [f.line for f in scan_text(src)]
        self.assertEqual(lines, sorted(lines))


class Cli(unittest.TestCase):
    def _write(self, directory, name, content):
        path = os.path.join(directory, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(content)
        return path

    def test_clean_file_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "Makefile", CLEAN)
            rc, out, _err = run_cli([path])
            self.assertEqual(rc, 0)
            self.assertIn("0 error(s), 0 warning(s)", out)

    def test_findings_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "Makefile",
                               "clean:\n\trm -f app\n")
            rc, out, _err = run_cli([path])
            self.assertEqual(rc, 1)
            self.assertIn("missing-phony", out)
            self.assertIn(path + ":1:", out)

    def test_info_only_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "Makefile",
                               ".PHONY: all\nall:\n\tmake -C sub\n")
            rc, out, _err = run_cli([path])
            self.assertEqual(rc, 0)
            self.assertIn("recursive-make-literal", out)

    def test_missing_file_exit_2(self):
        rc, _out, err = run_cli(["/nonexistent/Makefile"])
        self.assertEqual(rc, 2)
        self.assertIn("no such file", err)

    def test_no_args_exit_2(self):
        with self.assertRaises(SystemExit) as caught:
            run_cli([])
        self.assertEqual(caught.exception.code, 2)

    def test_directory_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._write(tmp, "Makefile", "clean:\n\trm -f app\n")
            self._write(tmp, "sub/GNUmakefile", CLEAN)
            self._write(tmp, "sub/rules.mk", "test:\n\t./run\n")
            self._write(tmp, "sub/makefile", CLEAN)
            self._write(tmp, "notes.txt", "clean:\n\trm -f app\n")
            self._write(tmp, "Makefile.bad", "clean:\n\trm -f app\n")
            rc, out, _err = run_cli([tmp])
            self.assertEqual(rc, 1)
            self.assertIn("4 file(s)", out)

    def test_empty_directory_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, _out, err = run_cli([tmp])
            self.assertEqual(rc, 2)
            self.assertIn("no Makefile", err)

    def test_stdin(self):
        rc, out, _err = run_cli(["-"],
                                stdin_text="clean:\n\trm -f app\n")
        self.assertEqual(rc, 1)
        self.assertIn("<stdin>:1:", out)

    def test_json_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "Makefile",
                               "clean:\n\trm -f app\n")
            rc, out, _err = run_cli(["--format", "json", path])
            self.assertEqual(rc, 1)
            data = json.loads(out)
            self.assertEqual(data["files"], 1)
            finding = data["findings"][0]
            self.assertEqual(finding["code"], "missing-phony")
            self.assertEqual(finding["line"], 1)
            self.assertEqual(finding["severity"], "warning")
            self.assertEqual(data["summary"]["warning"], 1)

    def test_multiple_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = self._write(tmp, "a.mk", CLEAN)
            b = self._write(tmp, "b.mk", CLEAN)
            rc, out, _err = run_cli([a, b])
            self.assertEqual(rc, 0)
            self.assertIn("2 file(s)", out)

    def test_scan_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "Makefile",
                               "clean:\n\trm -f app\n")
            found = scan_file(path)
            self.assertEqual([f.code for f in found],
                             ["missing-phony"])
            self.assertEqual(found[0].file, path)

    def test_version(self):
        with self.assertRaises(SystemExit) as caught:
            run_cli(["--version"])
        self.assertEqual(caught.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
