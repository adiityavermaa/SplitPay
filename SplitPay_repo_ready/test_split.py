import os
os.environ["DATABASE_URL"] = "sqlite:///:memory:"   # keeps tests off Neon

import math
import pytest
from app import split_amount, SPLIT_LIMIT


@pytest.mark.parametrize("amount, expected", [
    (500, [500]),
    (2000, [2000]),
    (2001, [2000, 1]),
    (4000, [2000, 2000]),
    (5250, [2000, 2000, 1250]),
])
def test_known_splits(amount, expected):
    assert split_amount(amount) == pytest.approx(expected)


@pytest.mark.parametrize("amount", [0.01, 1999.99, 2000.01, 2500.75, 12345.67])
def test_split_properties(amount):
    chunks = split_amount(amount)
    assert sum(chunks) == pytest.approx(amount)
    assert all(0 < c <= SPLIT_LIMIT for c in chunks)
    assert len(chunks) == math.ceil(amount / SPLIT_LIMIT)