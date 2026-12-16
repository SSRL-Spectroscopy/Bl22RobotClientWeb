"""The imaging sequence, run against the fake control server and the fake portal."""

import pytest

from robotweb.equipment import FRAME, REFERENCE
from robotweb.imaging import image_args
from robotweb.measure import MeasureError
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
        # the sample is placed and the SDD moved in, DET_X first; parked again DET_Y first
        "SAMPLE PLACE 8-CIRCLE LEFT 1 TRUE",
        "MOTOR MOVE OPTIC_VERT 73",
        "MOTOR MOVE DET_X 200",
        "MOTOR MOVE DET_Y 80",
        FE,
        "MOTOR MOVE DET_Y 130",
        "MOTOR MOVE DET_X 0",
        # Ni K: exchange the foil, optimise again, no second frame alignment
        "SAMPLE RETURN_FRAME 0 9",
        "SAMPLE RETURN_REF Fe",
        "SAMPLE GET_REF Ni",
        "SAMPLE GET_FRAME 0 9",
        "SCAN CALIBRATE_ENERGY Ni K Si-111",
        "SAMPLE PLACE 8-SLOT RIGHT 3 TRUE",
        "MOTOR MOVE OPTIC_VERT 73",
        "MOTOR MOVE DET_X 200",
        "MOTOR MOVE DET_Y 80",
        NI,
        "MOTOR MOVE DET_Y 130",
        "MOTOR MOVE DET_X 0",
        "SAMPLE RETURN_FRAME 0 9",
        "SAMPLE RETURN_REF Ni",
        "MOTOR MOVE SOL_VERT 25",
        "MOTOR MOVE PIPS_VERT 25",
    ])
    assert [r for r in sent if r.startswith("IMAGE ")] == [FE, NI]
    assert sent.count("SAMPLE CALIBRATE_FRAME") == 1
    assert sum(r.startswith("SAMPLE PLACE") for r in sent) == 2
    # nothing is scanned
    assert not any(word in r for r in sent for word in ("XAS", "GET_PHOTO"))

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
    # nothing else is done twice: the sample stays placed and the SDD stays in
    assert rig.sent().count("SAMPLE CALIBRATE_FRAME") == 1
    assert sum(r.startswith("SAMPLE PLACE") for r in rig.sent()) == 1
    assert rig.sent().count("MOTOR MOVE DET_Y 80") == 1


async def test_a_failed_imaging_stops_the_run(rig):
    rig.add("ABC-DEF", [M4])
    rig.server.refuse.add(("IMAGE", "IMAGE_SAMPLE"))
    done = await rig.run("image")
    assert done["state"] == "failed" and "refused" in done["detail"]
    assert rig.queue.items[0]["state"] == "loaded"
    assert rig.portal_writes()[-1] == ("ABC-DEF", "loaded")  # left where it is, for the cleanup


async def test_what_the_control_server_would_refuse_stops_the_start(rig):
    rig.portal.frames["ABC-DEF"]["positions"][0]["measurements"][0]["element"] = "Ca"
    rig.add("ABC-DEF", [M4])
    with pytest.raises(SequenceError, match="between 5000 and 32000 eV"):
        rig.engine.plan("image")


async def test_an_unknown_plate_or_barcode_is_not_imaged(rig):
    # the queue already refuses an unknown plate; image_args checks again
    rig.add("ABC-DEF", [M4])
    m = rig.queue.items[0]["measurements"][0]
    setup = rig.engine.science.setup(m, "Si-111")
    with pytest.raises(MeasureError, match="plate cannot be imaged"):
        image_args("ABC-DEF", {**m, "plate_type": "16-well"}, setup)
    with pytest.raises(MeasureError, match="barcode like AAA-AAA"):
        image_args("AB1-DEF", m, setup)


async def test_a_gas_plate_is_imaged(rig):
    rig.portal.frames["KQZ-TBW"]["positions"][0]["plate_type"] = "8-circle-gas"
    rig.add("KQZ-TBW", [M1])
    done = await rig.run("image")
    assert done["state"] == "finished", done["detail"]
    assert in_order(rig.sent(), [
        "SAMPLE PLACE 8-CIRCLE-AIR NONE 1 TRUE",
        "MOTOR MOVE DET_X 200",
        "IMAGE IMAGE_SAMPLE KQZ-TBW 8-CIRCLE-GAS LEFT-A 7612 1 0 Fe K 1.076936 4.242641",
        "MOTOR MOVE DET_X 0",
    ])


async def test_an_empty_queue_cannot_be_imaged(rig):
    with pytest.raises(SequenceError, match="no samples to image"):
        rig.engine.plan("image")


# ---- "Measure the queue (image alignment)" ------------------------------------------

FE_ALIGN = "IMAGE IMAGE_SAMPLE KQZ-TBW 8-CIRCLE LEFT-A 7612 1 0 Fe K 1.076936 8"
NI_ALIGN = "IMAGE IMAGE_SAMPLE KQZ-TBW 8-SLOT RIGHT-C 8833 1 0 Ni K 1.019549 8"


async def test_every_sample_is_imaged_and_placed_by_the_image_before_it_is_measured(rig):
    rig.add("KQZ-TBW", [M1, M3])
    done = await rig.run("measure_image")
    assert done["state"] == "finished", done["detail"]
    sent = rig.sent()

    assert in_order(sent, [
        "SAMPLE CALIBRATE_FRAME",
        "SAMPLE PLACE 8-CIRCLE LEFT 1 TRUE",
        # right after the placement: the image, with the Soller slits and the PIPS parked
        "MOTOR MOVE SOL_VERT 25",
        "MOTOR MOVE PIPS_VERT 25",
        "MOTOR MOVE OPTIC_VERT 73",
        "MOTOR MOVE DET_X 200",
        "MOTOR MOVE DET_Y 80",
        FE_ALIGN,
        "MOTOR MOVE DET_Y 130",
        "MOTOR MOVE DET_X 0",
        "IMAGE PLACE_BEAM",
        # then as usual
        "MOTOR MOVE OPTIC_VERT 5",
        "SCHEDULER GET_PHOTO KQZ-TBW_LEFT-A",
        "MOTOR MOVE OPTIC_VERT 73",
        "BEAMLINE AUTO_GAIN 6912 7127 8112 0 1 2 3",
        "BEAMLINE COLLECT_OFFSETS",
        "MOTOR MOVE DET_X 200",
        "MOTOR MOVE DET_Y 10",
        "SCAN START_XAS_FY_SCAN KQZ-TBW_LEFT-A 6912 8112 240 2400 8 619 40 599 80",
        "MOTOR MOVE DET_Y 130",
        "MOTOR MOVE DET_X 0",
        # the second measurement, in transmission: imaged with the SDD all the same
        "SAMPLE PLACE 8-SLOT RIGHT 3 FALSE",
        "MOTOR MOVE DET_X 200",
        "MOTOR MOVE DET_Y 80",
        NI_ALIGN,
        "MOTOR MOVE DET_Y 130",
        "MOTOR MOVE DET_X 0",
        "IMAGE PLACE_BEAM",
        "BEAMLINE COLLECT_OFFSETS",
        "SCAN START_XAS_SCAN KQZ-TBW_RIGHT-C 8133 9333 160 4800 4",
        "SAMPLE RETURN_FRAME 0 9",
    ])
    assert [r for r in sent if r.startswith("IMAGE ")] == [FE_ALIGN, "IMAGE PLACE_BEAM", NI_ALIGN, "IMAGE PLACE_BEAM"]
    # PLACE_BEAM sets the slits: no slit command between it and the offsets
    for start in (i for i, r in enumerate(sent) if r == "IMAGE PLACE_BEAM"):
        until = sent.index("BEAMLINE COLLECT_OFFSETS", start)
        assert not any("SET_SLIT_GAP" in r for r in sent[start:until])
    # the optimisation still sets them: for the detune and for the scan, per edge
    assert sum("SET_SLIT_GAP" in r for r in sent) == 4

    assert rig.portal_writes() == [
        ("KQZ-TBW", "scheduled"),
        ("KQZ-TBW", "loaded"),
        (M1, "done"),
        (M3, "done"),
        ("KQZ-TBW", "internal_storage"),
    ]
    assert rig.queue.items[0]["state"] == "done"


async def test_the_plain_measurement_still_sets_its_slits(rig):
    rig.add("KQZ-TBW", [M1, M3])
    assert (await rig.run("measure"))["state"] == "finished"
    assert sum("SET_SLIT_GAP" in r for r in rig.sent()) == 6
    assert not any(r.startswith("IMAGE ") for r in rig.sent())


async def test_a_focused_measurement_is_imaged_with_the_focused_beam(rig):
    rig.portal.frames["KQZ-TBW"]["positions"][0]["measurements"][0]["beam"] = "focused"
    rig.add("KQZ-TBW", [M1])
    done = await rig.run("measure_image")
    assert done["state"] == "finished", done["detail"]
    assert in_order(rig.sent(), [
        "SAMPLE PLACE 8-CIRCLE LEFT 1 TRUE",
        "MOTOR MOVE OPTIC_VERT 148",
        "MOTOR MOVE DET_X 200",
        "IMAGE IMAGE_SAMPLE KQZ-TBW 8-CIRCLE LEFT-A 7612 1 1 Fe K 1.076936 8",
        "IMAGE PLACE_BEAM",
    ])


async def test_soller_and_pips_are_raised_only_after_the_image(rig):
    rig.portal.frames["KQZ-TBW"]["positions"][0]["measurements"][0]["detection"] = "transmission_tfy"
    rig.add("KQZ-TBW", [M1])
    done = await rig.run("measure_image")
    assert done["state"] == "finished", done["detail"]
    sent = rig.sent()
    assert in_order(sent, [
        "SAMPLE PLACE 8-CIRCLE LEFT 1 TRUE",
        "MOTOR MOVE PIPS_VERT 25",
        "MOTOR MOVE DET_X 200",
        FE_ALIGN,
        "MOTOR MOVE DET_X 0",
        "IMAGE PLACE_BEAM",
        "MOTOR MOVE SOL_VERT 132",
        "MOTOR MOVE PIPS_VERT 132",
        "SCAN START_XAS_SCAN KQZ-TBW_LEFT-A 6912 8112 160 4800 4",
    ])
    # the detector never moves while they are raised
    raised = False
    for r in sent:
        if r in ("MOTOR MOVE SOL_VERT 132", "MOTOR MOVE PIPS_VERT 132"):
            raised = True
        assert not (raised and "DET_" in r)


async def test_a_gas_plate_is_imaged_for_the_alignment(rig):
    rig.portal.frames["KQZ-TBW"]["positions"][0]["plate_type"] = "8-circle-gas"
    rig.add("KQZ-TBW", [M1])
    done = await rig.run("measure_image")
    assert done["state"] == "finished", done["detail"]
    assert in_order(rig.sent(), [
        "SAMPLE PLACE 8-CIRCLE-AIR NONE 1 TRUE",
        "IMAGE IMAGE_SAMPLE KQZ-TBW 8-CIRCLE-GAS LEFT-A 7612 1 0 Fe K 1.076936 8",
        "IMAGE PLACE_BEAM",
    ])


async def test_a_refused_place_beam_stops_the_run(rig):
    rig.add("ABC-DEF", [M4])
    rig.server.refuse.add(("IMAGE", "PLACE_BEAM"))
    done = await rig.run("measure_image")
    assert done["state"] == "failed" and "refused" in done["detail"]
    assert not any("XAS" in r for r in rig.sent())
    assert rig.queue.items[0]["state"] == "loaded"


async def test_a_sample_that_cannot_be_imaged_stops_the_start_of_the_alignment_run(rig):
    rig.portal.frames["ABC-DEF"]["positions"][0]["measurements"][0]["element"] = "Ca"
    rig.add("ABC-DEF", [M4])
    with pytest.raises(SequenceError, match="between 5000 and 32000 eV"):
        rig.engine.plan("measure_image")
