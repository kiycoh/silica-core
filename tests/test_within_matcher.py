import pytest
from silica_core.kernel.recall.paths import within_matcher

def test_folders_and_files_match_by_equality_or_prefix():
    m = within_matcher(["Clienti/Rossi", "notes/a.md"])
    assert m("Clienti/Rossi/atto.pdf") and m("notes/a.md")
    assert not m("Clienti/Rossini/atto.pdf") and not m("notes/a.md.bak")

def test_case_is_never_folded():
    assert not within_matcher(["Clienti/Rossi"])("Clienti/rossi/atto.pdf")

def test_a_store_key_without_md_does_not_match_a_note_path():
    assert not within_matcher(["notes/a"])("notes/a.md")

def test_a_code_unit_matches_through_its_file():
    assert within_matcher(["src/a.py"], unit_files=lambda path: path.endswith(".py"))("src/a.py#120")

def test_a_name_ending_in_hash_digits_is_a_file_unless_the_caller_says_it_is_a_unit():
    # `b/secret.md#3` is a file name on disk; only a store key of a file the
    # code indexer splits is `file#offset`.
    assert not within_matcher(["b/secret.md"])("b/secret.md#3")
    assert not within_matcher(["src/a.py"])("src/a.py#120")
    assert not within_matcher(["b/secret.md"], unit_files=lambda path: path.endswith(".py"))("b/secret.md#3")

def test_a_non_ascii_digit_after_hash_is_never_a_unit_offset():
    # str.isdigit accepts "²"; read as an offset it would admit a file the list does not name
    assert not within_matcher(["src/a.py"], unit_files=lambda path: path.endswith(".py"))("src/a.py#²")

def test_an_empty_list_matches_nothing():
    assert not within_matcher([])("anything.md")

@pytest.mark.parametrize("bad", ["", "/", ".", "/etc", "a/../b"])
def test_entries_that_mean_the_whole_root_or_escape_it_are_refused(bad):
    with pytest.raises(ValueError):
        within_matcher([bad])

def test_a_long_list_of_files_answers_as_each_entry_would():
    entries = [f"notes/{i:04}.md" for i in range(5000)] + ["Clienti/Rossi", "a/b/c/", "src/a.py"]
    m = within_matcher(entries, unit_files=lambda path: path.endswith(".py"))
    admitted = ["notes/0000.md", "notes/4999.md", "notes/0001.md/x", "Clienti/Rossi", "Clienti/Rossi/atto.pdf",
                "Clienti/Rossi/2026/atto.pdf", "Clienti/Rossi/2026/", "a/b/c", "a/b/c/d/e.md", "src/a.py",
                "src/a.py#120", "Clienti/Rossi/#1"]
    refused = ["notes/5000.md", "notes", "notes/", "notes/0000.md#3", "Clienti", "Clienti/Rossini/atto.pdf",
               "a/b", "a/b/cc.md", "src/a.py#x", "", "/Clienti/Rossi"]
    assert [k for k in admitted if not m(k)] == [] and [k for k in refused if m(k)] == []
