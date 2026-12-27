# pyright: reportAttributeAccessIssue=false
"""Tests for the condition syntax check and the probe that tells a parse failure from false."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from libs.utils import infobool


class TestCheckSyntax(unittest.TestCase):

    def assertValid(self, condition):
        self.assertIsNone(infobool.check_syntax(condition), condition)

    def assertInvalid(self, condition, fragment):
        reason = infobool.check_syntax(condition)
        self.assertIsNotNone(reason, f"{condition!r} should not parse")
        self.assertIn(fragment, reason or "")

    def test_plain_operands(self):
        self.assertValid("Player.HasVideo")
        self.assertValid("Skin.HasSetting(Home.Widgets)")
        self.assertValid("Integer.IsGreater(Container(50).NumItems,0)")

    def test_unknown_operand_name_still_parses(self):
        # Kodi accepts any name and evaluates it false
        self.assertValid("Totally.BogusInfo")

    def test_operators(self):
        self.assertValid("A + B")
        self.assertValid("A | B")
        self.assertValid("!A")
        self.assertValid("!!A")
        self.assertValid("[A + B] | [C + !D]")
        self.assertValid("[A + [B | C]]")

    def test_bang_after_operand_is_misplaced(self):
        self.assertInvalid("Foo!Bar", "misplaced '!'")

    def test_bracket_after_operand_is_misplaced(self):
        self.assertInvalid("Foo[Bar]", "misplaced '['")

    def test_leading_binary_operator(self):
        self.assertInvalid("+ A", "misplaced '+'")
        self.assertInvalid("| A", "misplaced '|'")
        self.assertInvalid("] A", "misplaced ']'")

    def test_trailing_binary_operator(self):
        self.assertInvalid("A + ", "missing operand")
        self.assertInvalid("A |", "missing operand")

    def test_unbalanced_brackets(self):
        self.assertInvalid("[A + B", "unmatched '['")
        self.assertInvalid("A + B]", "unmatched ']'")

    def test_empty(self):
        self.assertInvalid("", "empty condition")
        self.assertInvalid("   ", "empty condition")

    def test_localize_brackets_are_presubstituted(self):
        self.assertValid("String.IsEqual(ListItem.Label,$LOCALIZE[31000])")
        self.assertValid("String.IsEqual(ListItem.Label,$LOCALIZE[$LOCALIZE[40211]])")
        self.assertValid("Integer.IsGreater(ListItem.Year,$NUMBER[2000])")

    def test_localize_keyword_is_case_sensitive(self):
        # Kodi matches only the literal "$LOCALIZE["; a lowercase one keeps its bracket
        self.assertInvalid("String.IsEqual(ListItem.Label,$Localize[31000])", "misplaced '['")

    def test_unclosed_localize_reaches_the_parser(self):
        # Kodi leaves an incomplete reference in place; its '[' still breaks the parse
        self.assertInvalid("String.IsEqual(ListItem.Label,$LOCALIZE[31000)", "missing ']'")

    def test_case_hint_only_when_the_keyword_is_miscased(self):
        self.assertInvalid("String.IsEqual(x,$localize[31000])", "must be uppercase")
        self.assertInvalid("String.IsEqual(x,$Localize[31000])", "must be uppercase")
        self.assertNotIn("uppercase", infobool.check_syntax("Foo[Bar]") or "")


class TestCheckCondition(unittest.TestCase):

    def test_sendable(self):
        self.assertIsNone(infobool.check_condition("Player.HasVideo"))
        self.assertIsNone(infobool.check_condition("[A + B] | !C"))

    def test_label_macros_are_invalid_in_conditions(self):
        for cond, macro in (("String.IsEqual($VAR[Foo],x)", "$VAR[]"),
                            ("String.IsEqual($INFO[Foo],x)", "$INFO[]"),
                            ("String.IsEqual($ESCINFO[Foo],x)", "$ESCINFO[]")):
            state, reason = infobool.check_condition(cond) or ("", "")
            self.assertEqual(state, infobool.STATE_INVALID)
            self.assertIn(macro, reason)

    def test_unresolved_param_needs_context(self):
        for cond in ("$PARAM[visible]", "Skin.HasSetting($PARAM[name])"):
            state, reason = infobool.check_condition(cond) or ("", "")
            self.assertEqual(state, infobool.STATE_NEEDS_CONTEXT)
            self.assertIn("$PARAM", reason)

    def test_leftover_exp_is_named(self):
        state, reason = infobool.check_condition("$EXP[Gone] + Player.HasVideo") or ("", "")
        self.assertEqual(state, infobool.STATE_INVALID)
        self.assertIn("unknown expression Gone", reason)

    def test_syntax_error_passes_through(self):
        state, reason = infobool.check_condition("Foo!Bar") or ("", "")
        self.assertEqual(state, infobool.STATE_INVALID)
        self.assertIn("misplaced '!'", reason)


@unittest.skipUnless(
    hasattr(infobool, "read_probe"),
    "live-probe helpers ship only with the editor plugin",
)
class TestStaticValue(unittest.TestCase):
    """Conditions whose value is the same in any state."""

    def test_literals_in_any_case(self):
        """The literals false, no, true and yes read the same in any case."""
        self.assertIs(infobool.static_value("False"), False)
        self.assertIs(infobool.static_value("no"), False)
        self.assertIs(infobool.static_value("YES"), True)

    def test_operators_follow_three_valued_logic(self):
        """An unknown operand stays unknown unless the other side settles the result."""
        self.assertIs(infobool.static_value("Skin.HasSetting(a) + false"), False)
        self.assertIs(infobool.static_value("Skin.HasSetting(a) | true"), True)
        self.assertIs(infobool.static_value("[Player.HasVideo + no] | !true"), False)
        self.assertIsNone(infobool.static_value("Skin.HasSetting(a) | false"))

    def test_unparsed_text_is_unknown(self):
        """Text that fails to parse, such as an unexpanded $PARAM, reads as unknown."""
        self.assertIsNone(infobool.static_value("[false"))
        self.assertIsNone(infobool.static_value("$PARAM[texture] + false"))

    def _answers(self, condition):
        """The condition's value on Kodi 21, 22 and 23."""
        return [infobool.static_value(condition, version) for version in (21, 22, 23)]

    def test_version_text_is_known_up_to_the_minor(self):
        """The major version settles a test; one that needs the minor or the build stays unknown."""
        for label in ("System.BuildVersion", "system.buildversionshort"):
            self.assertEqual(self._answers(f"String.StartsWith({label},22)"), [False, True, False])
            self.assertEqual(self._answers(f'String.StartsWith({label}, "22.")'), [False, True, False])
            self.assertEqual(self._answers(f"!String.StartsWith({label},2)"), [False, False, False])
            self.assertEqual(self._answers(f"String.StartsWith({label},22.1)"), [False, None, False])
            self.assertEqual(self._answers(f"String.IsEqual({label},22.0)"), [False, None, False])
            self.assertEqual(self._answers(f"String.Contains({label},22)"), [None, True, None])
            self.assertEqual(self._answers(f"String.EndsWith({label},22)"), [None, None, None])
            self.assertEqual(self._answers(f"String.StartsWith({label},System.BuildVersion)"), [None, None, None])

    def test_version_code_of_a_pre_release_is_the_last_release(self):
        """A test the alphas and the release answer differently stays unknown."""
        code = "System.BuildVersionCode"
        self.assertEqual(self._answers(f"String.StartsWith({code},22)"), [False, None, None])
        self.assertEqual(self._answers(f"Integer.IsGreaterOrEqual({code},22)"), [False, None, True])
        self.assertEqual(self._answers(f"Integer.IsGreater({code},17)"), [True, True, True])

    def test_version_as_a_number(self):
        """The short version reads as its major number, the full one as a time."""
        self.assertEqual(self._answers("Integer.IsGreater(System.BuildVersionShort,21)"), [False, True, True])
        self.assertEqual(self._answers("Integer.IsEqual(System.BuildVersionShort,22)"), [False, True, False])
        self.assertEqual(self._answers("Integer.IsLess(System.BuildVersionShort,22)"), [True, False, False])
        self.assertEqual(self._answers("Integer.IsOdd(System.BuildVersionShort)"), [None, None, None])
        self.assertEqual(self._answers("Integer.IsGreater(System.BuildVersion,21)"), [None, None, None])

    def test_version_test_joins_the_rest_of_the_condition(self):
        """Another operand decides only where the version leaves it open."""
        since_22 = "String.StartsWith(System.BuildVersion,22)"
        self.assertEqual(self._answers(f"{since_22} + Skin.HasSetting(a)"), [False, None, False])
        self.assertEqual(self._answers(f"{since_22} | Skin.HasSetting(a)"), [None, True, None])
        self.assertIsNone(infobool.static_value(since_22))

    def test_only_a_version_test_rules_a_condition_out(self):
        """A condition false whatever the version is not the version's doing."""
        since_22 = "String.StartsWith(System.BuildVersion,22)"
        self.assertTrue(infobool.version_rules_out(f"{since_22} + Skin.HasSetting(a)", 21))
        self.assertFalse(infobool.version_rules_out(since_22, 22))
        self.assertFalse(infobool.version_rules_out("false", 21))
        self.assertFalse(infobool.version_rules_out(f"{since_22} + false", 21))


class TestNegationProbe(unittest.TestCase):

    def _response(self, condition, direct, negated):
        return {"result": {condition: direct, infobool.negation_of(condition): negated}}

    def test_probe_booleans_pairs_the_condition_with_its_negation(self):
        self.assertEqual(
            infobool.probe_booleans("Player.HasVideo"),
            ["Player.HasVideo", "![Player.HasVideo]"],
        )

    def test_true(self):
        cond = "Window.IsActive(home)"
        self.assertEqual(infobool.read_probe(self._response(cond, True, False), cond),
                         infobool.STATE_TRUE)

    def test_false(self):
        cond = "Player.HasVideo"
        self.assertEqual(infobool.read_probe(self._response(cond, False, True), cond),
                         infobool.STATE_FALSE)

    def test_both_false_means_parse_failure(self):
        # a failed parse becomes a constant false; its negation is false too
        cond = "String.IsEqual($VAR[Foo],x)"
        self.assertEqual(infobool.read_probe(self._response(cond, False, False), cond),
                         infobool.STATE_INVALID)

    def test_missing_response_is_offline(self):
        self.assertEqual(infobool.read_probe(None, "A"), infobool.STATE_OFFLINE)
        self.assertEqual(infobool.read_probe({}, "A"), infobool.STATE_OFFLINE)
        self.assertEqual(infobool.read_probe({"error": {}}, "A"), infobool.STATE_OFFLINE)

    def test_partial_response_is_offline(self):
        self.assertEqual(infobool.read_probe({"result": {"A": True}}, "A"),
                         infobool.STATE_OFFLINE)

    def test_permission_gated_booleans_use_the_direct_value(self):
        # the permission layer answers the direct key, the evaluator the negation; they can disagree
        cond = "System.CanShutdown"
        self.assertEqual(infobool.read_probe(self._response(cond, True, True), cond),
                         infobool.STATE_TRUE)
        self.assertEqual(infobool.read_probe(self._response(cond, False, False), cond),
                         infobool.STATE_FALSE)


class TestInfoNames(unittest.TestCase):
    """Operand names checked against the generated Piers table."""

    @classmethod
    def setUpClass(cls):
        root = os.path.dirname(os.path.dirname(os.path.abspath(infobool.__file__)))
        with open(os.path.join(root, "..", "data", "piers", "infonames.json"), encoding="utf-8") as f:
            cls.names = infobool.info_name_sets(json.load(f))

    def unknown(self, condition):
        return infobool.unknown_infos(condition, self.names)

    def test_known_forms(self):
        self.assertEqual(self.unknown(
            "Window.IsVisible(1114) + !Skin.HasSetting(a.b) | Container(50).ListItem(1).Property(x.y)"
            " + ListItemNoWrap(2).Title + System.Platform.Linux + Player.Offset(1).Title + true"
            " + Control.HasFocus(3) + String.IsEqual(ListItem.Label,a.b)"), [])

    def test_typo_and_bare_word(self):
        self.assertEqual(self.unknown("!Window.IsVisble(1114) + Player.HasVideo + foo"),
                         ["Window.IsVisble(1114)", "foo"])

    def test_macros_are_left_alone(self):
        self.assertEqual(self.unknown("$EXP[name] + String.IsEmpty($INFO[ListItem.Label]) + $PARAM[x]"), [])

    def test_string_and_integer_arguments(self):
        """A String or Integer argument Kodi reads as an info is checked the way an operand is."""
        self.assertEqual(infobool.unknown_info_arguments(
            "String.IsEmpty(ListItem.Lable) + String.IsEqual(ListItem.Titel,$LOCALIZE[123])"
            " + String.IsEqual(ListItem.Label,foo) + Integer.IsGreater(Container.NumItem,-1)"
            ' + Integer.IsLess(5,ListItem.Year) + String.Contains("ListItem.Label",a)'
            " + String.StartsWith(Bad,a,b) + Integer.ValueOf(x)", self.names),
            [("String.IsEmpty", "ListItem.Lable"), ("String.IsEqual", "ListItem.Titel"),
             ("Integer.IsGreater", "Container.NumItem")])

    def test_split_info_keeps_dots_inside_params(self):
        self.assertEqual(infobool.split_info("Window(Home).Property(a.b)"),
                         [("window", "Home"), ("property", "a.b")])


if __name__ == "__main__":
    unittest.main()
