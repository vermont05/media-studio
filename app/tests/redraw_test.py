#!/usr/bin/env python3
"""The turnaround app's POST /api/redraw, unit-tested on the function itself: the wizard's pose-only run — the
picture(s) in, the re-posed picture(s) out and nothing else. Its view labels are checked the way the app checks a
generate, each target lays its own run out, the pose step is the whole run (no review gate, no 3D step), a cancel
stops it like any other run, and the plain refusals are the wizard's own messages. The flags a wizard picture
carries into generate (pose "drawn", posed, view "threequarter", view_yaw) are checked here too, since that is the
half the studio sends.

Run:  python3 tests/redraw_test.py
Nothing here touches a GPU, a real run dir, or port 8090: app/server.py is imported with OUT/WORK pointed at a temp
dir under /tmp, and its run_step (every GPU step) is stubbed to write the pictures pose_views.py and matte_views.py
would have written, so the test sees the run's files and the commands in order.
"""
import json
import sys
import tempfile
from pathlib import Path

from PIL import Image

APP = Path("/home/vermont/Hunyuan3D-2/turnaround/app")

sys.path.insert(0, str(APP))
import server  # noqa: E402  (the module inserts the turnaround root on sys.path itself)

UPLOAD_ID = "0123456789abcdef0123456789abcdef"
steps = []     # every stubbed step, in order, by script name
commands = []  # the same steps' full command lines, for the flags a run passed on


def check(condition, note):
    print(f"ok  {note}")
    assert condition, note


def png(path, width=240, height=320, tone=(200, 60, 60)):
    Image.new("RGB", (width, height), tone).save(path)
    return path


def work_folder(spec):
    """Park an analyzed upload the way /api/analyze left it (work/<id>/{analysis.json,sheet.png,figure_N.png})
    and hand back its id with the labels the wizard would post for it."""
    folder = server.WORK / UPLOAD_ID
    folder.mkdir(parents=True, exist_ok=True)
    figures = []
    for index, (label, tone) in enumerate(spec):
        name = f"figure_{index + 1}.png"
        png(folder / name, tone=tone)
        figures.append({"file": name, "label": label, "box": [0, 0, 200, 300], "facing": label, "symmetry": 0, "scores": {}})
    (folder / "analysis.json").write_text(json.dumps({"figures": figures}))
    png(folder / "sheet.png", width=900)
    return UPLOAD_ID, {figure["file"]: figure["label"] for figure in figures}


def fake_run_step(command, cwd, log_path, timeout=None):
    """The GPU steps, stubbed: pose_views.py writes the picture its layout draws, matte_views.py cuts it into views/."""
    script = Path(str(command[1])).name
    steps.append(script)
    commands.append(" ".join(str(part) for part in command[1:]))
    if script == "pose_views.py":
        out = Path(str(command[3]))
        out.mkdir(parents=True, exist_ok=True)
        layout = next(part for part in map(str, command) if part.startswith("--layout=")).split("=")[1]
        if layout == "four":
            png(out / "four.png", width=1792, height=1024, tone=(90, 120, 200))
        else:
            png(out / "front.png", width=768, height=1024, tone=(90, 120, 200))
    elif script == "matte_views.py":
        pose, views = Path(str(command[2])), Path(str(command[3]))
        views.mkdir(parents=True, exist_ok=True)
        if (pose / "four.png").is_file():
            for name in server.VIEW_ORDER:
                png(views / f"{name}.png", width=384, height=1024, tone=(200, 200, 60))
        elif (pose / "front.png").is_file():
            png(views / "front.png", width=768, height=1024, tone=(200, 200, 60))
    return ""


def drain():
    """The queued runs are the test's, not a worker's: empty the queue after each call."""
    while not server.jobs.empty():
        server.jobs.get_nowait()


def clear():
    steps.clear()
    commands.clear()


def refuse(body, needle, note):
    try:
        server.redraw(body)
    except server.UserError as error:
        check(needle in str(error), f"{note}: {error}")
        return
    raise AssertionError(f"{note}: {needle} was accepted")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="redraw-"))
    server.OUT, server.WORK = tmp / "out", tmp / "work"
    server.OUT.mkdir(parents=True), server.WORK.mkdir(parents=True)
    server.run_step = fake_run_step
    server.free_vram_mib = lambda: 24000   # the queue's GPU check, without a GPU

    print("== (a) a ¾ redraw of a sheet: its views in, ONE turned figure out, as a pose-only run")
    upload_id, labels = work_folder([("front", (200, 60, 60)), ("left", (60, 200, 60)), ("back", (60, 60, 200))])
    answer = server.redraw({"id": upload_id, "target": "threequarter", "labels": labels, "name": "wizard"})
    check(answer["target"] == "threequarter" and answer["layout"] == "threequarter", f"the answer names the redraw: {answer}")
    check(answer["view_yaw"] == server.THREEQUARTER_YAW, f"the angle the wizard is told is the app's own: {answer['view_yaw']}")
    run_dir = server.OUT / answer["run"]
    meta = server.read_meta(run_dir)
    check(meta["pose_only"] is True and meta["redraw_target"] == "threequarter", "the run is pose-only and says which redraw it is")
    check(meta["layout"] == "threequarter" and meta["engine"] == "pixal3d", f"one ¾ picture goes to the single-picture engine: {meta['layout']} {meta['engine']}")
    check(meta["view_yaw"] == server.THREEQUARTER_YAW, f"the run remembers the angle for solidify.py: {meta['view_yaw']}")
    check(meta["pose"] == "apose" and meta["pose_targets"] == ["four"], f"the pose step runs: {meta['pose']} {meta['pose_targets']}")
    check(isinstance(meta["seed"], int), f"every redraw draws with a fresh seed: {meta['seed']}")
    check(all((run_dir / "original" / f"{name}.png").is_file() for name in ("front", "left", "back")),
          "the chosen views are the run's originals")
    check((run_dir / "sheet.png").is_file(), "the sheet came along, as in a normal run")
    check(not (server.WORK / upload_id).exists(), "the upload folder belongs to this run and is gone")
    check(server.jobs.get_nowait() == run_dir, "the run is queued like any other")

    print("== (b) the pose step is the whole run: done, with pictures, and no 3D step")
    clear()
    server.process(run_dir)
    meta = server.read_meta(run_dir)
    check(meta["status"] == "done" and meta["stage"] is None, f"no review gate — the wizard is the review: {meta['status']}")
    check(meta.get("pose_approved") is True, "the run's own pose is approved, so a later run of its picture isn't gated either")
    check("pose" in meta.get("seconds", {}), f"the pose step timed: {meta['seconds']}")
    check((run_dir / "views" / "front.png").is_file(), "the redrawn picture is where the studio reads it: views/front.png")
    check(steps == ["pose_views.py", "matte_views.py"], f"exactly the pose step ran, in order: {steps}")
    check("--layout=threequarter" in commands[0] and "--yaw=40" in commands[0],
          f"pose_views.py was asked for the figure at the wizard's angle: {commands[0].split('--keep=')[-1]}")

    print("== (c) apose_view: one picture, its own angle kept")
    upload_id, labels = work_folder([("front", (200, 60, 60))])
    answer = server.redraw({"id": upload_id, "target": "apose_view", "labels": labels, "name": "keep-angle"})
    run_dir = server.OUT / answer["run"]
    meta = server.read_meta(run_dir)
    check(answer["layout"] == "view" and meta["layout"] == "view", f"the run asks pose_views.py for the picture's own angle: {answer['layout']}")
    check(meta["view_yaw"] is None, "its angle is not known, so solidify.py measures it")
    check(answer["view_yaw"] is None, "the studio is told no angle for this target")
    clear()
    server.process(run_dir)
    check(server.read_meta(run_dir)["status"] == "done", "the single-picture redraw finishes the same way")
    check((run_dir / "views" / "front.png").is_file(), "one matted figure out")
    check("--layout=view" in commands[0], f"the redraw keeps the picture's own camera: {commands[0]}")
    check("--yaw=None" not in commands[0], f"an angle that isn't known is sent as a number, not as None: {commands[0]}")

    print("== (d) apose_four: every view of the sheet redrawn in one image edit")
    upload_id, labels = work_folder([("front", (200, 60, 60)), ("left", (60, 200, 60)), ("back", (60, 60, 200))])
    answer = server.redraw({"id": upload_id, "target": "apose_four", "labels": labels, "name": "sheet"})
    run_dir = server.OUT / answer["run"]
    meta = server.read_meta(run_dir)
    check(answer["layout"] == "four" and meta["engine"] == "multiview", f"a redrawn sheet goes to the multi-view renderer: {meta['engine']}")
    clear()
    server.process(run_dir)
    check((run_dir / "pose" / "four.png").is_file(), "one canvas holds the four redrawn views")
    check(all((run_dir / "views" / f"{name}.png").is_file() for name in server.VIEW_ORDER),
          "the sheet is cut into front/right/back/left, ready for the next step")
    check(steps == ["pose_views.py", "matte_views.py"], f"no 3D work in a pose-only run: {steps}")
    check("--layout=four" in commands[0], f"all four views are redrawn in one image edit: {commands[0]}")
    drain()

    print("== (e) a cancelled redraw stops before any step")
    upload_id, labels = work_folder([("front", (200, 60, 60))])
    answer = server.redraw({"id": upload_id, "target": "threequarter", "labels": labels, "name": "cancelled"})
    run_dir = server.OUT / answer["run"]
    drain()
    server.cancel_run({"run": answer["run"]})
    check(server.read_meta(run_dir)["status"] == "cancelled", "a queued redraw cancels at once, like any run")
    clear()
    server.process(run_dir)
    check(steps == [], "the worker never starts its steps")
    check(server.read_meta(run_dir)["status"] == "cancelled", "and it stays cancelled")

    print("== (f) the plain refusals, in the wizard's words")
    upload_id, labels = work_folder([("front", (200, 60, 60)), ("left", (60, 200, 60)), ("back", (60, 60, 200))])
    refuse({"id": "not-an-upload-id", "target": "threequarter", "labels": labels}, "expired", "an upload that isn't there")
    refuse({"id": upload_id, "target": "backview", "labels": labels}, "isn't known", "a target the wizard doesn't ask for")
    refuse({"id": upload_id, "target": "threequarter", "labels": "front"}, "labels are missing", "labels that aren't a set of views")
    refuse({"id": upload_id, "target": "threequarter", "labels": {"figure_1.png": "front", "figure_9.png": "back"}},
           "don't match this image", "labels for figures the analysis didn't find")
    refuse({"id": upload_id, "target": "threequarter", "labels": {"figure_1.png": "front", "figure_2.png": "top"}},
           "don't match this image", "a view name the app doesn't use")
    refuse({"id": upload_id, "target": "threequarter", "labels": {"figure_1.png": "front", "figure_2.png": "front", "figure_3.png": "back"}},
           "used only once", "two figures both marked Front")
    refuse({"id": upload_id, "target": "threequarter", "labels": {"figure_1.png": "left", "figure_2.png": "right", "figure_3.png": "skip"}},
           "Mark one figure as Front", "a redraw with no front view")
    refuse({"id": upload_id, "target": "apose_view", "labels": labels}, "not a sheet",
           "keeping the angle of a whole sheet")
    check((server.WORK / upload_id).exists(), "a refused redraw leaves the upload for the wizard to post again")
    drain()

    print("== (g) solidify.py's turn flags: a known angle turns by that angle, otherwise it is measured")
    check(server.face_front_flags({"layout": "front"}) == [], "a front view isn't turned")
    check(server.face_front_flags({"layout": "view"}) == ["--face-front"], "an angle we don't know is measured")
    for yaw, flip in ((40, False), (40, True), (-30, True)):
        flags = server.face_front_flags({"layout": "view", "view_yaw": yaw}, flip=flip)
        check(flags == ["--face-front"], f"a ¾ picture's turn is measured, never taken from the angle asked for "
                                         f"(Qwen doesn't hold it, and +180 on top of --flip turned models twice): {flags}")
    check(server.face_front_flags({"layout": "view", "view_yaw": "a tail"}) == ["--face-front"], "a turn that isn't a number falls back to measuring")

    print("== (h) generating from a wizard picture: the flags pick the route, and nothing is re-drawn")
    upload_id, labels = work_folder([("front", (200, 60, 60)), ("left", (60, 200, 60)), ("back", (60, 60, 200))])
    body = {"id": upload_id, "labels": labels, "pose": "drawn", "posed": True, "view": "threequarter", "view_yaw": 40,
            "hands": {"fingers": 5}, "name": "wizard-run"}
    answer = server.generate(body)
    meta = server.read_meta(server.OUT / answer["run"])
    check(meta["engine"] == "pixal3d" and meta["styles"] == ["pbr"], f"a ¾ picture is one picture: the single-picture engine: {meta['engine']}")
    check(meta["layout"] == "view" and meta["view_yaw"] == 40.0, f"the run uses the picture's known angle: {meta['layout']} {meta['view_yaw']}")
    check(meta["pose"] == "drawn" and meta["posed"] is True, "the picture is used as drawn, and marked as already in an A-pose")
    check(meta["hands"] is not None, f"an A-pose picture's hands may be replaced: {meta['hands']}")
    check(meta["pose_targets"] == [], f"nothing re-poses a wizard picture: {meta['pose_targets']}")
    check(meta["view"] == "threequarter", f"the run records the picture's view for the studio: {meta['view']}")
    drain()

    upload_id, labels = work_folder([("front", (200, 60, 60)), ("left", (60, 200, 60))])
    answer = server.generate({"id": upload_id, "labels": labels, "pose": "drawn", "name": "as-drawn"})
    meta = server.read_meta(server.OUT / answer["run"])
    check(meta["engine"] == "multiview" and meta["posed"] is False and meta["view"] is None,
          f"a sheet as drawn goes to the multi-view renderer with no wizard flags: {meta['engine']} {meta['view']}")
    check(meta["layout"] == server.POSE_LAYOUT, f"its layout is the multi-view one: {meta['layout']}")
    check(meta["hands"] is None, "a picture as drawn has its hands left alone")
    check((server.OUT / answer["run"] / "views" / "right.png").is_file(),
          "one side gives the shape step its mirror, as a normal drawn run does")
    drain()

    upload_id, labels = work_folder([("front", (200, 60, 60))])
    try:
        server.generate({"id": upload_id, "labels": labels, "pose": "drawn", "view": "threequarter", "view_yaw": "a tail"})
        raise AssertionError("a turn that isn't a number was accepted")
    except server.UserError as error:
        check("isn't a number" in str(error), f"a picture with a turn we can't read: {error}")
    drain()

    print("== REDRAW OK")


if __name__ == "__main__":
    main()
