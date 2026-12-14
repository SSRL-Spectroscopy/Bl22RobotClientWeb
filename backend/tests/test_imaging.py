"""The imaging sequence, run against the fake control server and the fake portal."""

import pytest

from robotweb.equipment import FRAME, REFERENCE
from robotweb.sequence import SequenceError

from test_measure import M1, M2, M3, M4, beam_rig, in_order, rig  # noqa: F401  (fixtures)

FE = "IMAGE IMAGE_SAMPLE KQZ-TBW 8-CIRCLE LEFT-A 7612 1 0 Fe K 1.076936 4.242641"
NI = "IMAGE IMAGE_SAMPLE KQZ-TBW 8-SLOT RIGHT-C 8833 1 0 Ni K 1.019549 7.071068"


async def test_every_sample_is_imaged_once_per_element_and_edge(rig):
    # M1 and M2 are both Fe K on Left-A: one image for the two
    rig.add("KQZ-TBW", [M1, M2, M3])
    done = await rig.run("image")
    assert done["state"] == "finished", done["detail"]
    sent = rig.sent()

    assert in_order(sent, [
        "SAMPLE GET_FRAME 0 9",
        "SCHEDULER GET_BARCODE",
        # Fe K: the foil, then the optimisation as for an EXAFS scan with the SDD
        "SAMPLE RETURN_FRAME 0 9",
        "SAMPLE GET_REF Fe",
        "SAMPLE GET_FRAME 0 9",
        "BEAMLINE AUTO_GAS_FILL HELIUM 1 NITROGEN 0.58 NITROGEN 3 NITROGEN 0 NITROGEN 1 ARGON 0.33 1000 2000 2000",
        "BEAMLINE AUTO_DETUNE 7512 0.27416",
        "BEAMLINE ALIGN_TABLE",
        "BEAMLINE AUTO_GAIN 6912 7127 8112 0 1 2 3",
        "SCAN CALIBRATE_ENERGY Fe K Si-111",
        "SAMPLE CALIBRATE_FRAME",
        FE,
        # Ni K: exchange the foil, optimise again, no second frame alignment
        "SAMPLE RETURN_FRAME 0 9",
        "SAMPLE RETURN_REF Fe",
        "SAMPLE GET_REF Ni",
        "SAMPLE GET_FRAME 0 9",
        "SCAN CALIBRATE_ENERGY Ni K Si-111",
        NI,
        "SAMPLE RETURN_FRAME 0 9",
        "SAMPLE RETURN_REF Ni",
        "MOTOR MOVE SOL_VERT 25",
        "MOTOR MOVE PIPS_VERT 25",
    ])
    assert [r for r in sent if r.startswith("IMAGE ")] == [FE, NI]
    assert sent.count("SAMPLE CALIBRATE_FRAME") == 1
    # the control server places the sample and moves the detector itself; nothing is scanned
    assert not any(word in r for r in sent for word in ("SAMPLE PLACE", "DET_X", "XAS", "GET_PHOTO"))

    # the frame is reported, the measurements are not touched
    assert rig.portal_writes() == [
        ("KQZ-TBW", "scheduled"),
        ("KQZ-TBW", "loaded"),
        ("KQZ-TBW", "internal_storage"),
    ]
    item = rig.queue.items[0]
    assert item["state"] == "imaged" and {m["state"] for m in item["measurements"]} == {"queued"}
    assert rig.equipment.value(FRAME) is None and rig.equipment.value(REFERENCE) is None
    assert in_order(rig.log(), ["Imaged Left-A Fe K", "Imaged Right-C Ni K"])


async def test_the_plan_lists_the_images(rig):
    rig.add("KQZ-TBW", [M1, M3])
    rig.add("ABC-DEF", [M4])
    steps = rig.engine.plan("image")
    assert "Crystal Si-111: report 2 frame(s) to the portal as scheduled" in steps[0]
    images = [s.strip() for s in steps if s.strip().startswith("Image ")]
    assert images == [
        "Image Left-A Fe K at 7612 eV", "Image Right-C Ni K at 8833 eV", "Image Left-B Fe K at 7612 eV",
    ]
    assert rig.sent() == [] and rig.portal_writes() == []  # working out the plan sends nothing


async def test_the_queue_can_be_measured_after_it_was_imaged(rig):
    rig.add("ABC-DEF", [M4])
    assert (await rig.run("image"))["state"] == "finished"
    assert (await rig.run("measure"))["state"] == "finished"
    assert rig.portal_writes()[-2:] == [(M4, "done"), ("ABC-DEF", "internal_storage")]


async def test_an_imaging_without_beam_is_repeated(beam_rig):
    rig = beam_rig
    rig.add("ABC-DEF", [M4])
    rig.server.slow[("IMAGE", "IMAGE_SAMPLE")] = 0.4  # long enough for the beam to drop in it
    rig.engine.start("image", user="alice")
    await rig.until(lambda: rig.step().startswith("Image"))
    rig.current = 100.0
    await rig.until(lambda: rig.watch.held)
    rig.current = 500.0
    rig.server.slow.clear()
    assert (await rig.finish())["state"] == "finished"
    assert sum(r.startswith("IMAGE IMAGE_SAMPLE") for r in rig.sent()) == 2
    assert in_order(rig.log(), [
        "The beam was lost during the imaging of Left-B Fe K: it is repeated once the beam is back",
        "Image Left-B Fe K again at 7612 eV",
        "Imaged Left-B Fe K",
    ])
    # nothing else is done twice
    assert rig.sent().count("SAMPLE CALIBRATE_FRAME") == 1


async def test_a_failed_imaging_stops_the_run(rig):
    rig.add("ABC-DEF", [M4])
    rig.server.refuse.add(("IMAGE", "IMAGE_SAMPLE"))
    done = await rig.run("image")
    assert done["state"] == "failed" and "refused" in done["detail"]
    assert rig.queue.items[0]["state"] == "loaded"
    assert rig.portal_writes()[-1] == ("ABC-DEF", "loaded")  # left where it is, for the cleanup


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"plate_type": "8-circle-gas"}, "plate cannot be imaged"),
        ({"element": "Ca"}, "between 5000 and 32000 eV"),
    ],
)
async def test_what_the_control_server_would_refuse_stops_the_start(rig, change, message):
    position = rig.portal.frames["ABC-DEF"]["positions"][0]
    if "plate_type" in change:
        position["plate_type"] = change["plate_type"]
    else:
        position["measurements"][0].update(change)
    rig.add("ABC-DEF", [M4])
    with pytest.raises(SequenceError, match=message):
        rig.engine.plan("image")


async def test_an_empty_queue_cannot_be_imaged(rig):
    with pytest.raises(SequenceError, match="no samples to image"):
        rig.engine.plan("image")
