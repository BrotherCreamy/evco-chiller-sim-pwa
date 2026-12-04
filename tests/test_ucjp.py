"""The .ucjp container and the project's own properties."""
import random

import pytest

from evcosim import Project, ucjp


def test_container_round_trip(sample_path):
    blob = sample_path.read_bytes()
    xml = ucjp.unpack(blob)
    assert blob[:5] == b"KQYV1" and xml.startswith(b"\xef\xbb\xbf<?xml") and ucjp.pack(xml) == blob
    with pytest.raises(ValueError):
        ucjp.unpack(b"not a project file at all")


@pytest.mark.parametrize("seed", range(6))
def test_compression_round_trips_any_data(seed):
    rnd = random.Random(seed)
    words = [bytes(rnd.randrange(256) for _ in range(rnd.randint(1, 12))) for _ in range(40)]
    data = b"".join(rnd.choice(words) for _ in range(rnd.randint(0, 3000))) + bytes(rnd.randrange(256) for _ in range(seed * 7))
    assert ucjp.unpack(ucjp.pack(data)) == data


def test_project_properties(sample, tmp_path):
    text = sample.xml
    assert ucjp.project_property(text, "PrjName") == "Sample_Chiller" and ucjp.project_property(text, "NoSuchThing") is None
    renamed = ucjp.set_project_property(text, "PrjName", "Pump skid test")
    ucjp.write_xml(renamed, tmp_path / "renamed.ucjp")
    again = Project(tmp_path / "renamed.ucjp")
    assert (again.name, again.controller_code, len(again.ents)) == ("Pump skid test", "EPK3DXP", len(sample.ents))
    with pytest.raises(ValueError):
        ucjp.set_project_property(text, "PrjName", "a <b>")
    with pytest.raises(KeyError):
        ucjp.set_project_property(text, "NoSuchThing", "x")
    assert ucjp.set_project_property(renamed, "PrjName", "Sample_Chiller") == text


def test_controller_properties_move_between_projects(sample):
    text = sample.xml
    mine = ucjp.hardware_profile(text)
    assert set(mine) == {"PrjCRNCode"} and "EPK3DXP" in mine["PrjCRNCode"]
    other = {"PrjCRNCode": mine["PrjCRNCode"].replace("EPK3DXP", "EPK4DHQ"),
             "E_TCPIP_IpAddress": "<E_TCPIP_IpAddress><type>CJ_STRING</type><value>192.168.0.2</value></E_TCPIP_IpAddress>"}
    moved = ucjp.apply_hardware(text, other)
    assert Project(xml=moved).controller_code == "EPK4DHQ" and ucjp.project_property(moved, "E_TCPIP_IpAddress") == "192.168.0.2"
    assert ucjp.hardware_profile(moved) == other
    assert ucjp.apply_hardware(moved, mine) == text                    # nothing else was touched
