"""Zoom guiado: qué texto en pantalla se está nombrando (services/guided_zoom/matching.py)."""
import pytest

from apps.videos.services.guided_zoom import matching
from apps.videos.services.guided_zoom.matching import (
    Box, Keyframe, Line, build_lines, pick_targets, same_target, score_lines, spoken_tokens, tokens,
)
from apps.videos.services.guided_zoom.ocr import OcrWord

from .slide import say


def word(text, x, y, w=100, h=30, conf=95.0):
    return OcrWord(text=text, x=x, y=y, w=w, h=h, conf=conf)


def line(text, x, y, w=300, h=30):
    box = Box(x, y, w, h)
    return Line(box=box, tokens=tuple(tokens(text)), target=box)


LEFT = line("Balanceador de carga", 100, 200)
RIGHT = line("Base de datos", 1400, 200)
BOTTOM = line("Cola de tareas", 700, 800)
SLIDE = [Keyframe(time=0.0, lines=(LEFT, RIGHT, BOTTOM))]


def targets(spans):
    return [span.box for span in spans]


def test_tokens_are_lowercase_without_accents_or_stopwords():
    assert tokens("Los Servidores de la Aplicación") == ["servidores", "aplicacion"]
    assert tokens("bases de datos, 2024 y APIs") == ["bases", "datos", "apis"]
    assert tokens("el año del diseño") == ["año", "diseño"]
    assert tokens("") == [] and tokens("de la y") == []


def test_a_misread_or_inflected_long_word_still_matches():
    assert matching.similar("balanceador", "balanceadcr")  # an OCR misreading
    for singular, plural in (("servidor", "servidores"), ("cliente", "clientes"), ("node", "nodes"), ("api", "apis")):
        assert matching.similar(singular, plural) and matching.similar(plural, singular)
    assert not matching.similar("mes", "me") and not matching.similar("red", "redis")
    assert not matching.similar("cola", "cosa")  # short words must be equal
    assert not matching.similar("servidor", "seguridad")


def test_words_side_by_side_are_a_line_and_stacked_lines_share_a_target():
    lines = build_lines([
        word("Balanceador", 750, 289, 260), word("de", 1026, 289, 51), word("carga", 1090, 297, 115),
        word("Load", 753, 353, 71, 22), word("balancer", 837, 353, 134, 22),
        word("Clientes", 151, 287, 167, 33),  # same row, another box: far to the left
        word("PostgreSQL", 153, 744, 182, 27),
    ])

    by_tokens = {item.tokens: item for item in lines}
    assert set(by_tokens) == {("balanceador", "carga"), ("load", "balancer"), ("clientes",), ("postgresql",)}
    label = by_tokens[("balanceador", "carga")]
    # The two lines of the label are framed together, whichever is named.
    assert label.target == by_tokens[("load", "balancer")].target
    assert (label.target.y, label.target.y2) == (289, 375)
    assert by_tokens[("clientes",)].target == by_tokens[("clientes",)].box
    assert by_tokens[("postgresql",)].target == by_tokens[("postgresql",)].box


def test_a_long_list_frames_the_named_line_with_its_neighbours_only():
    lines = build_lines([word(f"punto{i}", 100, 100 + 40 * i, 200, 30) for i in range(6)])

    third = lines[2]
    assert (third.target.y, third.target.y2) == (140, 250)


def test_the_named_line_scores_highest_and_a_phrase_more_than_a_word():
    spoken = spoken_tokens(say([(1.0, "pasan por el balanceador de carga")]))
    at_phrase = score_lines([LEFT, RIGHT, BOTTOM], spoken, now=2.6)
    assert at_phrase[0] > matching.MIN_SCORE and at_phrase[1] == at_phrase[2] == 0

    one_word = score_lines([LEFT, RIGHT, BOTTOM], spoken_tokens(say([(1.0, "la carga")])), now=1.4)
    assert 0 < one_word[0] < at_phrase[0]


def test_a_word_written_on_every_line_does_not_pick_one():
    lines = [line("Servicio de pagos", 0, 0), line("Servicio de envíos", 0, 300), line("Servicio de usuarios", 0, 600)]
    spoken = spoken_tokens(say([(1.0, "cada servicio")]))

    assert max(score_lines(lines, spoken, now=1.4)) < matching.MIN_SCORE


def test_words_outside_the_window_do_not_count():
    spoken = spoken_tokens(say([(10.0, "balanceador de carga")]))

    assert score_lines([LEFT], spoken, now=10.0 - matching.LOOK_AHEAD_SECONDS - 0.3) == [0.0]
    assert score_lines([LEFT], spoken, now=11.0 + matching.LOOK_BEHIND_SECONDS + 0.3) == [0.0]


def test_the_targets_follow_what_is_named_in_order_and_return_to_the_default():
    words = say([
        (2.0, "primero el balanceador de carga"),
        (6.0, "después la base de datos"),
        (10.0, "y por último la cola de tareas"),
    ])

    spans = pick_targets(SLIDE, words, duration=24.0)

    assert targets(spans) == [None, LEFT.target, RIGHT.target, BOTTOM.target, None]
    assert spans[0].start == 0.0 and spans[-1].end == 24.0
    assert all(a.end == b.start for a, b in zip(spans, spans[1:]))
    # The frame leaves for a target about when its name is said...
    assert 2.0 <= spans[1].start <= 3.6
    # ...and goes back to the default IDLE_SECONDS after the last mention.
    assert spans[-1].start == pytest.approx(12.66 + matching.IDLE_SECONDS, abs=1.0)


def test_nothing_named_keeps_the_default_for_the_whole_clip():
    spans = pick_targets(SLIDE, say([(1.0, "hola qué tal cómo andan hoy")]), duration=10.0)

    assert [(span.start, span.end, span.box) for span in spans] == [(0.0, 10.0, None)]
    assert targets(pick_targets([], say([(1.0, "balanceador de carga")]), duration=5.0)) == [None]
    assert targets(pick_targets(SLIDE, [], duration=5.0)) == [None]
    assert targets(pick_targets(SLIDE, [{"text": "carga"}, {"start": "x", "text": "carga"}, None], duration=5.0)) == [None]


def test_a_target_stays_its_minimum_dwell_even_if_another_is_named_right_away():
    words = say([(2.0, "balanceador de carga base de datos cola de tareas")])

    spans = pick_targets(SLIDE, words, duration=12.0)

    on_target = [span for span in spans if span.box is not None]
    assert on_target[0].box == LEFT.target
    assert all(span.end - span.start >= matching.MIN_DWELL_SECONDS for span in on_target)


def test_bouncing_between_two_names_does_not_move_on_every_word():
    words = say([(2.0, "carga datos carga datos carga datos carga datos")], word_seconds=0.3)

    spans = pick_targets(SLIDE, words, duration=10.0)

    changes = [span for span in spans if span.box is not None]
    assert len(changes) <= 2  # eight words in 2.4 s: at most one change, never eight
    assert all(span.end - span.start >= matching.MIN_DWELL_SECONDS for span in changes)


def test_a_short_pause_between_two_targets_does_not_go_back_to_the_default():
    gap = matching.IDLE_SECONDS + 1.0  # idle long enough to go back, but the next name comes right after
    words = say([(2.0, "balanceador de carga"), (2.76 + gap, "base de datos")])

    assert targets(pick_targets(SLIDE, words, duration=14.0)) == [None, LEFT.target, RIGHT.target, None]


def test_a_target_that_leaves_the_screen_is_dropped():
    other_slide = Keyframe(time=5.0, lines=(line("Conclusiones", 800, 100),))
    words = say([(2.0, "balanceador de carga")])

    spans = pick_targets([SLIDE[0], other_slide], words, duration=12.0)

    assert targets(spans) == [None, LEFT.target, None]
    assert spans[1].end == pytest.approx(5.0, abs=matching.STEP_SECONDS)


def test_overlapping_boxes_are_the_same_target():
    assert same_target(Box(0, 0, 100, 100), Box(5, 5, 100, 100))
    assert not same_target(Box(0, 0, 100, 100), Box(80, 0, 100, 100))
    assert same_target(None, None) and not same_target(None, Box(0, 0, 1, 1))
