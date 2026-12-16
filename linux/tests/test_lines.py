"""Port of the tests in clients/core/src/lines.rs."""

import pytest

from freefall_linux import lines as L
from freefall_linux.lines import LineError, parse


def test_parses_the_demo_script_and_elements():
    assert parse("move 640 360") == L.Move(640, 360)
    assert parse("click 640 360 right x2") == L.Click(640, 360, L.RIGHT, 2)
    assert parse(r'type "hello \"you\"\n"') == L.Type('hello "you"\n')
    assert parse("press cmd+Space") == L.Press(("cmd", "space"))
    assert parse("press #3") == L.PressElement(3)
    assert parse("click #3") == L.PressElement(3)
    assert parse('type #2 "Jev"') == L.TypeElement(2, "Jev")
    assert parse("focus #9") == L.FocusElement(9)
    assert parse('say "This is a dry run."') == L.NoInput("say")
    assert L.point(parse("drag 1 2 3 4")) == (1, 2)
    assert parse("hold Control") == L.Hold("control")
    assert parse("hold mouse") == L.Hold("mouse_left")
    assert parse("hold mouse right") == L.Hold("mouse_right")
    assert parse("release mouse") == L.Release("mouse_left")
    assert parse("release all") == L.Release("all")
    with pytest.raises(LineError):
        parse("hold mouse sideways")


def test_reads_lines_as_models_write_them():
    assert parse("CLICK 10, 20") == L.Click(10, 20)
    assert parse("click 10.6 20.5") == L.Click(11, 20)  # half to even
    assert parse("right_click 3 4") == L.Click(3, 4, L.RIGHT)
    assert parse("double_click 3 4") == L.Double(3, 4)
    assert parse("hover 3 4") == L.Move(3, 4)
    assert parse("sleep 250 ms") == L.Wait(250)
    for line, keys in [
        ("hotkey ctrl + t", ("ctrl", "t")),
        ("press cmd++", ("cmd", "+")),
        ("press cmd+,", ("cmd", ",")),
    ]:
        assert parse(line) == L.Press(keys), line
    for line, text in [
        ("type hello", "hello"),
        ("write 'hi'", "hi"),
        ('type: "a"', "a"),
        (r'type "it\'s"', "it's"),
        (r'type "C:\dir"', r"C:\dir"),
        ('type "a" b', '"a" b'),
    ]:
        assert parse(line) == L.Type(text), line


def test_parses_open():
    line = parse('open "Notepad"')
    assert line == L.Open("Notepad")
    assert L.posts_input(line), "open acts, so the mode gate applies"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "click",
        "click 1",
        "click 1 2 sideways",
        "click 1 2 x9",
        "click 1e3 2",
        "click1 2",
        'type "cut off',
        'type ""',
        "press",
        "press a++b",
        "press +",
        "focus 3",
        "press #0",
        "press #3 x2",
        "right_click #3",
        "type #2 hello",
        "hold mouse sideways",
        "wait 99999",
        "scroll 0 0 0 2147483648",
        'open ""',
        'open "a\nb"',
        "rm -rf /",
    ],
)
def test_rejects_malformed_lines(bad):
    with pytest.raises(LineError):
        parse(bad)


def test_rejects_text_over_the_limit():
    with pytest.raises(LineError):
        parse('type "' + "a" * (L.MAX_TYPE_CHARS + 1) + '"')
    assert parse('type "' + "a" * L.MAX_TYPE_CHARS + '"') == L.Type("a" * L.MAX_TYPE_CHARS)


def test_wait_and_no_input_lines_post_nothing():
    assert not L.posts_input(parse("wait 10"))
    assert not L.posts_input(parse('done "ok"'))
    assert L.is_element(parse("focus #1")) and not L.is_element(parse("click 1 2"))
