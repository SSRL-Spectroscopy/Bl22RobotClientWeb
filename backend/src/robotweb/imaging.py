"""The imaging sequence: takes a 2D image of every queued sample.

A sequence of its own (agreed on 2026-12-11): it runs no XANES or EXAFS scan
and reports no measurement to the portal. It works through the queue like the
measurement sequence (measure.py) and shares its steps:

- every queued frame is reported to the portal as "scheduled", then "loaded"
  and "internal_storage" as it comes and goes;
- the frame is fetched and its barcode checked;
- for every element and edge the reference foil is exchanged and the beamline
  optimised, as for an EXAFS scan with the SDD;
- the frame is aligned in the beam, once;
- every sample is imaged once per element and edge the portal lists for it,
  whatever the state of those measurements.

For every image the sample is placed in the beam, OPTIC_VERT set for the
unfocused beam and the SDD moved in (DET_X, then DET_Y); afterwards the SDD
is parked again (DET_Y, then DET_X). In between the control server does the
imaging (IMAGE IMAGE_SAMPLE): it sets the slits and the mono, takes the image
and stores it. If the beam was lost during it, the imaging alone is repeated
once the beam is back.

This module also holds the image alignment of "Measure the queue (image
alignment)" (agreed on 2026-12-15): the measurement sequence, in which every
sample is imaged right after it was placed, and the control server then moves
it to where the image shows it and sets the slits (IMAGE PLACE_BEAM). The
measurement does not set the slits itself after that.
"""

import re
from typing import TYPE_CHECKING

from . import measure
from . import science as sci
from .equipment import FILTER, REFERENCE
from .measure import MeasureError
from .science import ScienceError, Setup, table_edge

if TYPE_CHECKING:
    from .sequence import Context, SequenceEngine

# The image is taken this far above the absorption edge.
ABOVE_EDGE_EV = 500.0
# What IMAGE IMAGE_SAMPLE accepts.
ENERGY_MIN, ENERGY_MAX = 5000.0, 32000.0
BEAM_MAX_MM = 10.0
# Where the SDD stands for an image: further out than for a scan (DET_Y_IN).
DET_Y_IMAGE = 80.0
_BARCODE = re.compile(r"^[A-Z]{3}-[A-Z]{3}$")
_POSITION = re.compile(r"^(LEFT|RIGHT)-[A-H]$")
# Plate types as IMAGE IMAGE_SAMPLE writes them. The portal lists the samples
# of a gas plate on the left side.
_PLATES = {"8-circle": "8-CIRCLE", "8-slot": "8-SLOT", "8-circle-gas": "8-CIRCLE-GAS"}
# Always with the SDD, for now.
_IS_SDD = 1
# The largest horizontal beam the image alignment may choose, in mm.
ALIGN_BEAM_H_MM = 8.0

_SKIPPED_FRAME_STATES = {"mismatch"}


def _frames_to_run(queue_items: list[dict]) -> list[dict]:
    return [i for i in queue_items if i["state"] not in _SKIPPED_FRAME_STATES and i["measurements"]]


def _targets(science, item: dict) -> list[dict]:
    """One entry per sample, element and edge of the frame, in run order.
    Each is set up like an EXAFS scan with the SDD and an unfocused beam: the
    beamline is optimised for that, and its slits are the largest beam."""
    seen: set[tuple[str, str, str]] = set()
    targets = []
    for m in science.ordered(item["measurements"]):
        key = (str(m["position"]).upper(), m["element"], table_edge(m["edge"]))
        if key in seen:
            continue
        seen.add(key)
        targets.append({**m, "technique": "exafs", "detection": "transmission_sdd", "beam": "unfocused"})
    return targets


def image_args(barcode: str, m: dict, s: Setup, *, align: bool = False) -> dict:
    """The parameters of the image_sample command (commands.py). Refuses
    what the control server would refuse, in words an operator can act on.

    For "Image the queue" the beam is unfocused and the largest beam is the
    slits of the setup. For the image alignment (align) the beam is that of
    the measurement and the largest horizontal beam is ALIGN_BEAM_H_MM."""
    what = f"{m['position']} {s.element} {s.edge}"
    if not _BARCODE.fullmatch(barcode):
        raise MeasureError(f"Frame {barcode}: the control server images frames with a barcode like AAA-AAA only.")
    plate = _PLATES.get(str(m.get("plate_type", "")).lower())
    if plate is None:
        raise MeasureError(f"{what}: a sample on a '{m.get('plate_type')}' plate cannot be imaged.")
    position = str(m["position"]).upper()
    if not _POSITION.fullmatch(position):
        raise MeasureError(f"'{m['position']}' is not a sample position such as Left-A.")
    energy = s.edge_energy + ABOVE_EDGE_EV
    if not ENERGY_MIN <= energy <= ENERGY_MAX:
        raise MeasureError(
            f"{what}: the image would be taken at {energy:.0f} eV, and the control server images "
            f"between {ENERGY_MIN:.0f} and {ENERGY_MAX:.0f} eV only."
        )
    slit_h = ALIGN_BEAM_H_MM if align else s.slit_h
    if not (0 <= s.slit_v <= BEAM_MAX_MM and 0 <= slit_h <= BEAM_MAX_MM):
        raise MeasureError(f"{what}: the slits of its scan are outside 0 to {BEAM_MAX_MM:.0f} mm.")
    return {
        "barcode": barcode, "plate": plate, "position": position, "energy": energy,
        "sdd": _IS_SDD, "focused": int(align and s.is_focused),
        # the edge as the tables of the control server write it (K, L-3)
        "element": s.element, "edge": table_edge(s.edge),
        "slit_v": s.slit_v, "slit_h": slit_h,
    }


# ---- before the start -------------------------------------------------------------


def check(engine: "SequenceEngine") -> None:
    """Raises MeasureError if the run cannot start now."""
    equipment = engine.equipment
    for item, word in ((REFERENCE, "reference foil"), (FILTER, "FY filter")):
        if not equipment.is_known(item):
            raise MeasureError(f"The backend does not know which {word} is loaded. Declare it first.")
    if engine.science is None or engine.portal is None or engine.crystal is None:
        raise MeasureError("The imaging sequence is not available in this backend.")
    cut = engine.crystal.cut
    if cut is None:
        raise MeasureError("The crystal values are not known. Press Reload in the crystal panel first.")
    frames = _frames_to_run(engine.queue.items)
    if not frames:
        raise MeasureError("The queue holds no samples to image.")
    foils: set[str] = set()
    for item in frames:
        try:
            targets = _targets(engine.science, item)
        except ScienceError as exc:
            raise MeasureError(f"Frame {item['barcode']}: {exc}.") from exc
        for m in targets:
            try:
                setup = engine.science.setup(m, cut)
            except ScienceError as exc:
                raise MeasureError(f"{m['position']} {m['element']} {m['edge']}: {exc}.") from exc
            foils.add(setup.foil_element)
            image_args(item["barcode"], m, setup)
    if engine.references is not None:
        missing = sorted(foil for foil in foils if engine.references.is_missing(foil))
        if missing:
            raise MeasureError(
                f"The instrument has no reference foil for: {', '.join(missing)}. Remove the measurements "
                "that need it from the queue, or load the foil and read the references again."
            )


# ---- run ----------------------------------------------------------------------


async def run(ctx: "Context") -> None:
    cut = ctx.crystal.cut
    if cut is None:
        raise MeasureError("The crystal values are not known.")
    ctx.needs_beam = True
    frames = _frames_to_run(ctx.queue.items)
    for item in frames:
        ctx.queue.mark(item["barcode"], "queued")

    scheduled: set[str] = set()  # frames this run reported as scheduled
    try:
        async with ctx.section("start", f"Crystal {cut}: report {len(frames)} frame(s) to the portal as scheduled"):
            for item in frames:
                await measure._schedule(ctx, item["barcode"], scheduled)
            await measure._motor(ctx, "OPTIC_VERT", sci.OPTIC_VERT_PIPE)
        while True:
            # Pick the next frame only after the checkpoint: while the run is
            # paused, the operator may change the frames not yet started.
            await ctx.checkpoint()
            item = next(
                (i for i in _frames_to_run(ctx.queue.items) if i["state"] in ("queued", "scheduled")), None
            )
            if item is None:
                break
            await measure._schedule(ctx, item["barcode"], scheduled)
            where = f"container {item['container']}, slot {item['slot']}"
            async with ctx.section(f"frame:{item['barcode']}", f"Frame {item['barcode']} from {where}"):
                await _run_frame(ctx, item, cut)
            scheduled.discard(item["barcode"])
        async with ctx.section("end", "Return the reference foil and the FY filter, park the Soller slits and the PIPS"):
            await measure._return_foil_and_filter(ctx)
            await measure._motor(ctx, "SOL_VERT", sci.SOL_VERT_PARKED)
            await measure._motor(ctx, "PIPS_VERT", sci.PIPS_VERT_PARKED)
    except Exception as exc:
        from .sequence import _Aborted  # here, because sequence.py imports this module

        if not isinstance(exc, _Aborted):  # an abort is the operator's own decision
            ctx.log("Operator attention needed: the run stopped.", "error")
            await ctx.notify("BL22HT_Run_stopped", f"The imaging run stopped and needs an operator: {exc}")
        raise
    finally:
        await measure._release(ctx, scheduled)


async def _run_frame(ctx: "Context", item: dict, cut: str) -> None:
    if await measure._get_frame(ctx, item) is None:
        return
    aligned = False
    edge = None  # None at the start of every frame: each frame is optimised at least once
    for m in _targets(ctx.science, item):
        await ctx.checkpoint()
        setup = ctx.science.setup(m, cut)
        name = f"{setup.element} {setup.edge}"
        if setup.edge_key != edge:
            ctx.log(f"New element or edge: {name}")
            async with ctx.section(
                f"edge:{setup.edge_key}", f"{name}: reference foil {setup.foil_element}, optimise the beamline"
            ):
                await measure._exchange(ctx, item, setup)
                edge = setup.edge_key
                await ctx.checkpoint()  # waits until there is beam
                await measure._optimise(ctx, setup)
        if not aligned:
            async with ctx.section("align", "Align the frame in the beam"):
                await measure._align_frame(ctx)
            aligned = True
        await _image(ctx, item["barcode"], m, setup)
    await measure._return_frame(ctx, item, "imaged")


async def _image(ctx: "Context", barcode: str, m: dict, s: Setup) -> None:
    """Image one sample: place it, move the SDD in, image, park the SDD. An
    imaging during which the beam was lost is repeated, the imaging only,
    until one ran with beam throughout."""
    args = image_args(barcode, m, s)
    await ctx.command(
        "place_sample", {"where": measure.place_argument(m)}, label=f"Place sample {m['position']} of {barcode}"
    )
    await _shoot(ctx, args, f"{m['position']} {s.element} {s.edge}")


async def _shoot(ctx: "Context", args: dict, what: str) -> None:
    """Image the sample that stands in the beam: OPTIC_VERT for the beam of
    the image, the SDD in, the image, the SDD parked."""
    # The Soller slits and the PIPS must be parked whenever the SDD moves.
    await measure._motor(ctx, "SOL_VERT", sci.SOL_VERT_PARKED)
    await measure._motor(ctx, "PIPS_VERT", sci.PIPS_VERT_PARKED)
    # Where it stands during a measurement with that beam. The frame
    # alignment leaves it parked.
    await measure._motor(ctx, "OPTIC_VERT", sci.OPTIC_VERT_CAP if args["focused"] else sci.OPTIC_VERT_PIPE)
    await measure._motor(ctx, "DET_X", sci.DET_X_IN)
    await measure._motor(ctx, "DET_Y", DET_Y_IMAGE)
    again = ""
    while True:
        losses = ctx.beam_losses
        # The command waits first if the beam is lost right now.
        await ctx.command("image_sample", args, label=f"Image {what}{again} at {args['energy']:.0f} eV")
        if ctx.beam_losses == losses:
            break
        ctx.log(f"The beam was lost during the imaging of {what}: it is repeated once the beam is back", "error")
        again = " again"
    await measure._motor(ctx, "DET_Y", sci.DET_Y_PARKED)
    await measure._motor(ctx, "DET_X", sci.DET_X_PARKED)
    ctx.log(f"Imaged {what}")


# ---- the measurement sequence with image alignment ----------------------------------


def check_measure(engine: "SequenceEngine") -> None:
    """Raises MeasureError if "Measure the queue (image alignment)" cannot
    start now: what stops the measurement sequence, and any sample the
    control server would refuse to image."""
    measure.check(engine)
    cut = engine.crystal.cut
    for item in measure._frames_to_run(engine.queue.items):
        for m in measure._open_measurements(item):
            image_args(item["barcode"], m, engine.science.setup(m, cut), align=True)


async def run_measure(ctx: "Context") -> None:
    ctx.log("Image alignment: every sample is imaged after it was placed, then moved and the slits set by the image")
    await measure.run(ctx, after_place=_align_by_image)


async def _align_by_image(ctx: "Context", barcode: str, m: dict, s: Setup) -> None:
    """Right after the sample was placed: image it with the beam of the
    measurement, then let the control server move the sample to where the
    image shows it and set the slits."""
    await _shoot(ctx, image_args(barcode, m, s, align=True), f"{m['position']} {s.element} {s.edge}")
    await ctx.command("place_beam", label="Move the sample and set the slits by the image")
