from itertools import permutations

import pytest

from gate import Result, decide


HEAD = "32481ae93ae6df38b13e37c38ba4cd5e9e174bc0"
OLD = "0027abbf601b11328f95fd28d02b81f2bb8390f4"
BUILD = Result(HEAD, "build", 1, True)
PASS = Result(HEAD, "tests", 1, True)
FAIL = Result(HEAD, "tests", 2, False)
STALE = Result(OLD, "tests", 3, True)


def test_empty():
    assert decide(HEAD, []) == "wait"


def test_missing_job():
    assert decide(HEAD, [BUILD]) == "wait"


def test_all_green():
    assert decide(HEAD, [PASS, BUILD]) == "ship"


def test_retry_failed():
    assert decide(HEAD, [BUILD, PASS, FAIL]) == "hold"


def test_next_retry_passed():
    recovered = Result(HEAD, "tests", 3, True)
    assert decide(HEAD, [BUILD, FAIL, recovered]) == "ship"


def test_duplicate_delivery():
    assert decide(HEAD, [BUILD, PASS, PASS]) == "ship"


EVENTS = {"build": BUILD, "pass1": PASS, "fail2": FAIL, "old": STALE}


@pytest.mark.parametrize("order", list(permutations(EVENTS)), ids="-".join)
def test_failed_retry_blocks_deploy(order):
    events = [EVENTS[key] for key in order]
    assert decide(HEAD, events) == "hold"
