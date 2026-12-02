"""The science helpers, checked against the tables and mappings in config/."""

import json
import shutil
from pathlib import Path

import pytest

from robotweb.science import (
    Science,
    ScienceError,
    _load_gas_rules,
    crystal_cut,
    detune_factor,
    gas_mix,
    num,
    table_edge,
)

CONFIG = Path(__file__).resolve().parents[2] / "config"


@pytest.fixture(scope="module")
def science() -> Science:
    return Science(CONFIG)


def measurement(**changes) -> dict:
    base = {
        "element": "Cu", "edge": "K", "technique": "xanes", "detection": "transmission",
        "beam": "unfocused", "plate_type": "8-circle", "position": "Left-A",
    }
    return {**base, **changes}


def test_edge_notation():
    assert [table_edge(e) for e in ("K", "L3", "l-3", "L1")] == ["K", "L-3", "L-3", "L-1"]
    for bad in ("", "L", "X3", "L33"):
        with pytest.raises(ScienceError):
            table_edge(bad)


def test_table_lookups(science):
    assert science.edge_energy("Fe", "K") == 7112
    assert science.edge_energy("Pt", "L3") == 11564
    assert science.emission_energy("Fe", "K") == pytest.approx(6399.47, abs=0.01)
    with pytest.raises(ScienceError, match="no edge energy"):
        science.edge_energy("Xx", "K")


def test_reference_foil_mapping(science):
    assert science.reference_foil("Cu", "K") == ("Cu", "K")  # not listed: its own foil
    assert science.reference_foil("Pt", "L3") == ("Pt", "L-3")
    assert science.reference_foil("Gd", "L3") == ("Fe", "K")
    assert science.reference_foil("Gd", "L1") == ("Ni", "K")
    assert science.reference_foil("Gd", "L2") == ("Co", "K")
    assert science.reference_foil("Yb", "L2") == ("Ta", "L-3")
    assert science.reference_foil("Sr", "K") == ("Zr", "K")


def test_fy_filter_only_for_tfy(science):
    assert science.setup(measurement(element="Fe", detection="transmission_tfy"), "Si-111").fy_filter == "MN-3"
    assert science.setup(measurement(element="Fe"), "Si-111").fy_filter == ""
    assert science.setup(measurement(element="Mn", detection="transmission_tfy"), "Si-111").fy_filter == ""
    assert science.setup(measurement(element="Pt", edge="L3", detection="transmission_tfy"), "Si-111").fy_filter == ""


def test_scan_settings(science):
    xanes = science.setup(measurement(), "Si-111")
    assert (xanes.e1, xanes.e2, xanes.scan_points, xanes.scan_time) == (8779, 9279, 2500, 50)
    exafs = science.setup(measurement(technique="exafs"), "Si-111")
    assert (exafs.e1, exafs.e2, exafs.scan_points, exafs.scan_time) == (8779, 9979, 4800, 160)
    sdd = science.setup(measurement(detection="transmission_sdd"), "Si-111")
    assert (sdd.scan_points, sdd.scan_time) == (2000, 100)
    assert (sdd.roi1_min, sdd.roi1_size, sdd.roi2_min, sdd.roi2_size) == (784, 40, 764, 80)
    sdd_exafs = science.setup(measurement(detection="transmission_sdd", technique="exafs"), "Si-111")
    assert (sdd_exafs.scan_points, sdd_exafs.scan_time) == (2400, 240)
    assert (xanes.sweeps, exafs.sweeps) == (4, 4)
    assert (sdd.sweeps, sdd_exafs.sweeps) == (8, 8)  # more sweeps with the SDD


def test_slits(science):
    assert science.setup(measurement(), "Si-111").slit_h == 6.0
    assert science.setup(measurement(plate_type="8-slot"), "Si-111").slit_h == 10.0
    assert science.setup(measurement(plate_type="8-circle-gas"), "Si-111").slit_h == 6.0
    assert science.setup(measurement(detection="transmission_sdd"), "Si-111").slit_h == pytest.approx(4.2426, abs=1e-4)
    assert science.setup(measurement(detection="transmission_sdd", beam="focused"), "Si-111").slit_h == 10.0
    assert science.setup(measurement(), "Si-111").slit_v == pytest.approx(-4.7e-5 * 9029 + 1.43)
    assert science.setup(measurement(element="Mo"), "Si-111").slit_v == pytest.approx(0.4877, abs=1e-3)
    assert science.setup(measurement(element="Sn"), "Si-111").slit_v == 0.4  # never below 0.4 mm


def test_detune_keeps_the_low_energy_cap():
    assert detune_factor(4000, "Si-111") == 0.45
    assert detune_factor(5000, "Si-111") == pytest.approx(0.45)
    assert detune_factor(7500, "Si-111") == pytest.approx(0.275)
    assert detune_factor(12000, "Si-111") == 0.1
    assert detune_factor(10000, "Si-220") == 0.45
    assert detune_factor(16000, "Si-220") == pytest.approx(0.325)
    assert detune_factor(25000, "Si-220") == 0.2
    assert detune_factor(9000, "something else") == 0.2


def gas_rule(e_min, e_max, helium=0, nitrogen=0, argon=0) -> dict:
    return {
        "energy_min_eV": e_min, "energy_max_eV": e_max,
        "helium_bar": helium, "nitrogen_bar": nitrogen, "argon_bar": argon,
    }


def gas_chambers(tmp_path, *chambers):
    """Rules loaded from one file per chamber, written into tmp_path."""
    loaded = []
    for index, rules in enumerate(chambers):
        path = tmp_path / f"i{index}.json"
        path.write_text(json.dumps({"fills": rules}))
        loaded.append(_load_gas_rules(path))
    return tuple(loaded)


def test_gas_mix_of_the_config_files(science):
    # Cu K XANES, mid energy 9029 eV
    assert science.setup(measurement(), "Si-111").gas_mix == (
        "NITROGEN 1.13 NITROGEN 0 NITROGEN 1 ARGON 0.32 NITROGEN 1 ARGON 0.51 2000 2000 2000"
    )
    # every energy gives 3 x (gas, bar, gas, bar) and 3 voltages the control server knows
    for energy in (1000, 4500, 6000, 9000, 15000, 19999, 20000, 40000):
        words = gas_mix(science._gas, energy).split()
        assert len(words) == 15
        assert set(words[0:12:2]) <= {"HELIUM", "NITROGEN", "ARGON"}
        assert set(words[12:]) <= {"1000", "2000"}


def test_gas_mix_picks_the_rule_by_energy(tmp_path):
    one = [gas_rule(5000, 7000, nitrogen=1.1), gas_rule(7000, 9000, nitrogen=1.5, argon=0.3)]
    chambers = gas_chambers(tmp_path, one, [gas_rule(5000, 9000, nitrogen=2)], [gas_rule(5000, 9000, argon=2.5)])
    tail = " NITROGEN 2 NITROGEN 0 ARGON 2.5 ARGON 0 2000 2000 2000"
    assert gas_mix(chambers, 6999.9) == "NITROGEN 1.1 NITROGEN 0" + tail
    assert gas_mix(chambers, 7000) == "NITROGEN 1.5 ARGON 0.3" + tail  # the lower limit belongs to the rule


def test_gas_mix_outside_the_ranges_uses_the_nearest_rule(tmp_path):
    rules = [gas_rule(9000, 12000, nitrogen=3), gas_rule(5000, 7000, nitrogen=1), gas_rule(7500, 9000, nitrogen=2)]
    chambers = gas_chambers(tmp_path, rules, rules, rules)

    def first(energy):
        return gas_mix(chambers, energy).split()[1]

    assert first(100) == "1" and first(4999) == "1"  # below the first rule
    assert first(12000) == "3" and first(40000) == "3"  # above the last rule
    assert first(7200) == "1" and first(7300) == "2"  # in a gap


def test_helium_lowers_the_voltage_of_its_chamber(tmp_path):
    chambers = gas_chambers(
        tmp_path,
        [gas_rule(5000, 9000, helium=1, nitrogen=0.3)],
        [gas_rule(5000, 9000, helium=0.5, nitrogen=1)],  # 0.5 bar is not more than 0.5 bar
        [gas_rule(5000, 9000, helium=0.51, argon=0.4)],
    )
    assert gas_mix(chambers, 6000) == "HELIUM 1 NITROGEN 0.3 HELIUM 0.5 NITROGEN 1 HELIUM 0.51 ARGON 0.4 1000 2000 1000"


@pytest.mark.parametrize(
    ("rules", "message"),
    [
        ([], "at least one rule"),
        ([gas_rule(5000, 5000, nitrogen=1)], "energy_min_eV below energy_max_eV"),
        ([{**gas_rule(5000, 6000, nitrogen=1), "argon_bar": "a lot"}], "needs a number for 'argon_bar'"),
        ([{"energy_min_eV": 5000, "energy_max_eV": 6000, "nitrogen_bar": 1}], "needs a number for 'helium_bar'"),
        ([gas_rule(5000, 6000, nitrogen=-1)], "negative pressure"),
        ([gas_rule(5000, 6000)], "fills no gas"),
        ([gas_rule(5000, 6000, helium=1, nitrogen=1, argon=0.5)], "three gases"),
        ([gas_rule(5000, 6000, nitrogen=2, argon=1.5)], "adds up to 3.5 bar"),
        ([gas_rule(5000, 6000, nitrogen=0.5)], "the least is 0.8 bar"),
        ([gas_rule(5000, 6000, nitrogen=1, argon=0.1)], "below 0.2 bar"),
        ([gas_rule(5000, 7000, nitrogen=1), gas_rule(6999, 8000, nitrogen=2)], "overlap"),
    ],
)
def test_a_broken_gas_file_is_reported(tmp_path, rules, message):
    path = tmp_path / "i1.json"
    path.write_text(json.dumps({"fills": rules}))
    with pytest.raises(ScienceError, match=message) as error:
        _load_gas_rules(path)
    assert "i1.json" in str(error.value)


def test_a_missing_gas_file_stops_the_start(tmp_path):
    shutil.copytree(CONFIG, tmp_path / "config", ignore=shutil.ignore_patterns("motor_rules"))
    Science(tmp_path / "config")
    (tmp_path / "config" / "gas_mixer" / "i2.json").unlink()
    with pytest.raises(ScienceError, match="gas_mixer/i2.json"):
        Science(tmp_path / "config")


def test_order_of_measurements(science):
    ms = [
        measurement(id="a", element="Ni", detection="transmission_sdd"),
        measurement(id="b", element="Fe", detection="transmission_sdd", beam="focused"),
        measurement(id="c", element="Fe", detection="transmission_sdd"),
        measurement(id="d", element="Fe", detection="transmission_tfy"),
        measurement(id="e", element="Ni"),
        measurement(id="f", element="Fe"),
    ]
    assert [m["id"] for m in science.ordered(ms)] == ["f", "d", "c", "b", "e", "a"]


def test_crystal_cut_and_numbers():
    assert crystal_cut(3.13) == "Si-111" and crystal_cut(1.92) == "Si-220"
    assert crystal_cut(2.5) is None and crystal_cut(None) is None
    assert [num(v) for v in (8779.0, 1.0156, 0.0, 4.242640687, 0.27416)] == ["8779", "1.0156", "0", "4.242641", "0.27416"]


def test_broken_mapping_file_is_reported(tmp_path):
    for name in ("xray_edges.csv", "xray_fluorescence_lines.csv", "fy_filters.json"):
        (tmp_path / name).write_bytes((CONFIG / name).read_bytes())
    shutil.copytree(CONFIG / "gas_mixer", tmp_path / "gas_mixer")
    (tmp_path / "reference_foils.json").write_text(json.dumps({"Ba": {"L1": "Cr K"}}))
    with pytest.raises(ScienceError, match="needs a 'default' entry"):
        Science(tmp_path)
    (tmp_path / "reference_foils.json").write_text(json.dumps({"Ba": {"default": "Vanadium"}}))
    with pytest.raises(ScienceError, match="is not '<element> <edge>'"):
        Science(tmp_path)
