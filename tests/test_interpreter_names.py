"""Matching a requested interpreter's name, as written in an email, to Boostlingo's interpreters (interpreter_names).
Every name here is made up."""

import pytest

from interpreter_names import ids_of, ids_text, match, score, split_names

PEOPLE = [{"id": 1, "name": "Shayma Example"}, {"id": 2, "name": "Shayma Sample"}, {"id": 3, "name": "Sophia Binh Example"},
          {"id": 4, "name": "Sam Sample"}, {"id": 5, "name": "Samir Example"}, {"id": 6, "name": "Maria Lopez"}, {"id": 7, "name": "Mario Lopez"}]


@pytest.mark.parametrize("asked, speaks, picked", [
    ("Sophia Example", set(), 3),          # a middle name costs nothing
    ("Sofia Exampel", set(), 3),           # two slips, nobody else close
    ("Maria Lopes", set(), 6),            # clearly closer than Mario
    ("Sam", set(), 4),                    # a first name said in full beats the start of one
    ("Shaima", set(), None),              # two Shaymas: the scheduler chooses
    ("Shaima", {2}, 2),                   # ... unless only one is listed for the language
    ("Lopez", set(), None),               # a family name two people share
    ("Jose Perez", set(), None),          # nobody close
])
def test_a_name_is_picked_only_when_it_is_clear(asked, speaks, picked):
    m, = match(asked, PEOPLE, speaks)
    assert m["picked"] == picked


def test_each_word_written_matches_a_different_word_of_theirs():
    assert score("Sam Sample", "Sam Sample") == 1.0
    assert score("Sam Sample", "Shayma Sample") < 0.9, "Sam is not the start of Sample twice over"


def test_options_list_the_closest_first_and_those_for_the_language_first_among_equals():
    m, = match("Shayma", PEOPLE, {2})
    assert [o["id"] for o in m["options"]][:2] == [2, 1] and m["options"][0]["speaks"]
    assert match("Nobody Atall", PEOPLE)[0]["options"] == []


def test_several_names_and_ids():
    assert split_names("Sam Sample or Shayma Example, Maria & Mario") == ["Sam Sample", "Shayma Example", "Maria", "Mario"]
    assert [m["picked"] for m in match("Sam Sample or Shayma Exampel", PEOPLE)] == [4, 1]
    assert ids_of("12, 34 x 12") == [12, 34] and ids_of([5, "6"]) == [5, 6] and ids_text([12, 34]) == "12,34"
