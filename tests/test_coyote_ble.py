"""coyote_ble.is_coyote: which advertisements are Coyotes. One that gives
the protocol's name, or one from an address a slot holds whatever it gives
-- firmware from the DG-Lab 4.x app can leave the name out (privacy
broadcast). An unknown device with no name is never one."""

import pytest

from coyote_ble import is_coyote

ADDR = "DC:A2:9C:BE:A2:0C"


def test_the_name_is_enough():
    assert is_coyote("47L121000", "11:22:33:44:55:66")
    assert is_coyote(" 47L121000 ", "11:22:33:44:55:66")


def test_a_known_address_is_enough_without_the_name():
    assert is_coyote("", ADDR, [ADDR])
    assert is_coyote(None, ADDR, ["", ADDR])
    assert is_coyote("", ADDR.lower(), [ADDR])          # case doesn't matter


@pytest.mark.parametrize("name, address, known", [
    ("", ADDR, []),                     # hiding its name, and nobody's: no
    ("", ADDR, ["11:22:33:44:55:66"]),
    ("47L12100", ADDR, []),             # close isn't the name
    ("Coyote", ADDR, [""]),
    ("", "", [ADDR]),
    ("", None, [ADDR]),
])
def test_anything_else_is_not(name, address, known):
    assert not is_coyote(name, address, known)
