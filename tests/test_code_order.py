# SPDX-License-Identifier: AGPL-3.0-only
"""In what order the code units of a search are shown (kernel/code/codeorder.py)."""
from silica_core.kernel.code.codeorder import ordered


def _units(*names: str) -> dict[tuple[str, int], str]:
    """`file.py:Title` -> {(file, offset): title}, one after the other."""
    return {(name.split(":")[0], i): name.split(":")[1] for i, name in enumerate(names)}


def _ordered(titles: dict[tuple[str, int], str], question: str) -> list[str]:
    """The files, best first, of units that search ranked as listed."""
    scores = {key: 1 / (60 + rank) for rank, key in enumerate(titles, 1)}
    return [f"{path}:{titles[path, off]}" for path, off in ordered(scores, titles, [question])]


def test_the_definition_of_a_name_in_the_question_comes_before_what_uses_it():
    units = _units("calls.py:run", "more.py:walk", "router.py:RouterGroup.handleRoute")
    assert _ordered(units, "who calls handleRoute at start")[0] == "router.py:RouterGroup.handleRoute"
    assert _ordered(units, "RouterGroup.handleRoute")[0] == "router.py:RouterGroup.handleRoute"
    units = _units("calls.py:run", "more.py:walk", "args.py:parse_args")
    assert _ordered(units, "where does parse_args read the config")[0] == "args.py:parse_args"


def test_a_plain_word_of_the_question_names_nothing():
    units = _units("calls.py:run", "more.py:walk", "open.py:open")
    assert _ordered(units, "how files open and close")[0] == "calls.py:run"


def test_a_capital_that_only_opens_a_sentence_names_nothing():
    units = _units("calls.py:run", "more.py:walk", "parse.py:Parse")
    assert _ordered(units, "Parse the header of a file")[0] == "calls.py:run"
    assert _ordered(units, "Parse")[0] == "parse.py:Parse"


def test_the_file_with_the_name_comes_before_another_that_defines_it_too():
    units = _units("compat.py:JsonReader", "json_reader.py:JsonReader")
    assert _ordered(units, "JsonReader")[0] == "json_reader.py:JsonReader"


def test_a_file_with_more_of_the_answer_comes_before_one_with_a_single_unit():
    units = _units("one.py:lone", "many.py:first", "many.py:second", "many.py:third")
    assert _ordered(units, "how requests are retried")[0] == "many.py:first"


def test_tests_and_examples_come_after_the_code_unless_they_are_asked_for():
    for path in ("tests/retry.py", "pkg/retry_test.go", "src/retry.spec.ts", "examples/retry.py", "RetryTests.cs"):
        units = _units(f"{path}:retry", "src/client.py:send")
        assert _ordered(units, "how requests are retried")[0] == "src/client.py:send", path
        assert _ordered(units, "which tests or examples cover retries")[0] == f"{path}:retry", path
    units = _units("src/latest.py:newest", "src/client.py:send")
    assert _ordered(units, "how requests are retried")[0] == "src/latest.py:newest"


def test_a_file_name_or_a_version_names_no_symbol():
    units = _units("openapi.py:schema", "request.py:Request.json")
    for question in ("openapi.json", "config.json", "setup.py"):
        assert _ordered(units, question)[0] == "openapi.py:schema", question
    units = _units("release.py:notes", "two.py:2")
    assert _ordered(units, "v1.2")[0] == "release.py:notes"


def test_the_name_of_a_file_that_is_there_names_no_symbol():
    units = _units("Cargo.toml:package", "ser.rs:toml")
    assert _ordered(units, "Cargo.toml")[0] == "Cargo.toml:package"


def test_a_cipher_suite_is_no_test():
    units = _units("src/CipherSuite.kt:CipherSuite", "src/Cache.kt:Cache")
    assert _ordered(units, "which cipher is chosen")[0] == "src/CipherSuite.kt:CipherSuite"


def test_a_method_called_as_a_file_ends_is_still_a_method():
    units = _units("calls.py:run", "more.py:walk", "models.py:Response.json")
    assert _ordered(units, "Response.json")[0] == "models.py:Response.json"


def test_only_what_tests_are_called_counts_as_a_test():
    for path in ("tls/CipherSuite.go", "ast/TypeSpec.ts"):
        assert _ordered(_units(f"{path}:pick", "src/client.py:send"), "how is it chosen")[0] == f"{path}:pick", path
    for path in ("Tests/Retry.swift", "Test/Retry.cs", "RetrySpec.scala", "RetrySuite.scala"):
        assert _ordered(_units(f"{path}:retry", "src/client.py:send"), "how is it sent")[0] == "src/client.py:send", path


def test_nothing_ranked_is_nothing_ordered():
    assert ordered({}, {}, ["anything"]) == []
