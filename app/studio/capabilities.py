"""Machine-readable job forms for GET /api/modules.

The registry supplies the installed actions and availability; this file supplies their
request fields. Voice choices come from the same constants used by validation.
"""
from . import modules


def _field(kind, **options):
    return {"type": kind, **options}


def describe(config):
    _, catalog = modules.catalog(config)
    voice = modules.load_api(modules.manifest_for("voice", config))
    traits = [trait for group in voice.ATTRIBUTES.values() for trait in group]
    speak = {
        "text": _field("string", required_unless="texts", max_length=voice.MAX_TEXT),
        "texts": _field("list", item_type="string", min_items=1, max_items=100,
                        required_unless="text", output_order="input order"),
        "model": _field("enum", choices=list(voice.MODEL_CHOICES), default="omnivoice"),
        "mode": _field("enum", choices=sorted({mode for modes in voice.MODES.values() for mode in modes}),
                       choices_by_model={key: list(value) for key, value in voice.MODES.items()}, default="clone"),
        "description": _field("string", required_if="model=qwen3,mode=design", alias="voice"),
        "instruct": _field("list", item_type="enum", choices=traits,
                           groups=voice.ATTRIBUTES, applies_to_models=["omnivoice"],
                           applies_to_modes=["design", "clone"]),
        "voice": _field("voice_id", required_if="mode=clone", choices_if={"model=qwen3,mode=preset": voice.QWEN_SPEAKERS}),
        "voice_ids": _field("list", item_type="voice_id", required_if="mode=dialogue"),
        "language": _field("string", default="auto", choices_by_model={
            "omnivoice": ["auto", *voice.LANGUAGES], "qwen3": voice.QWEN_LANGUAGES,
            "chatterbox": list(voice.CHATTER_LANGS)}),
        "seed": _field("int", default=-1, min=-1, max=2**31-1),
        "duration_seconds": _field("int", default=0, min=0, max=600),
        "steps": _field("int", default=32, min=8, max=64),
        "guidance": _field("number", default=2.0, min=1, max=4),
        "speed": _field("number", default=1.0, min=0.5, max=2),
        "denoise": _field("bool", default=True),
        "takes": _field("int", default=1, min=1, max=4),
        "reference_text": _field("string"),
    }
    specs = {
        "voice": {"speak": {"models": list(voice.MODEL_CHOICES), "params": speak,
                             "preset_voices": voice.QWEN_SPEAKERS, "sound_tags": voice.SOUND_TAGS,
                             "output_kind": "audio", "output_format": "wav"},
                  "clone_from": {"models": list(voice.MODEL_CHOICES), "params": {**speak,
                      "inputs": _field("list", item_type="audio_asset_id", required=True, min_items=1, max_items=1)}},
                  "transcribe": {"models": [voice.TRANSCRIBER], "params": {
                      "inputs": _field("list", item_type="asset_id", required=True, min_items=1, max_items=1)}}},
        "music": {"song": {"models": ["ace_step_v1_5_turbo_lm_1_7b"], "params": {
            "idea": _field("string", required=True, max_length=400),
            "length": _field("enum", choices=["30 s", "1 min", "2 min", "3 min"], default="2 min"),
            "instrumental": _field("bool", default=False), "lyrics": _field("string"),
            "caption": _field("string"), "seed": _field("int", default=-1)}},
                  "cover": {"params": {"idea": _field("string", required=True, max_length=400),
                    "length": _field("enum", choices=["30 s", "1 min", "2 min", "3 min"], default="2 min"),
                    "instrumental": _field("bool", default=False), "lyrics": _field("string"),
                    "caption": _field("string"), "seed": _field("int", default=-1),
                    "inputs": _field("list", item_type="audio_asset_id", required=True, min_items=1, max_items=1)}}},
        "image": {key: {"params": {"prompt": _field("string", required=True, max_length=4000),
                    "model": _field("enum", choices=["z_image_twinflow_turbo", "qwen_image_21_turbo_7B", "qwen_image_edit_plus_20B"], default="z_image_twinflow_turbo"),
                    "shape": _field("enum", choices=["Square", "Landscape", "Portrait"], default="Square"),
                    "count": _field("int", default=1, min=1, max=4), "seed": _field("int", default=-1),
                    "enhance": _field("bool", default=False), **({"inputs": _field("list", item_type="image_asset_id", required=True, min_items=1, max_items=1)} if key == "edit" else {})}}
                  for key in ("generate", "edit")},
        "video": {key: {"params": {"prompt": _field("string", required=True, max_length=2000),
                    "shape": _field("enum", choices=["Landscape 16:9", "Portrait 9:16", "Square 1:1"], default="Landscape 16:9"),
                    "length": _field("enum", choices=["Auto", "3 s", "5 s", "8 s"], default="Auto"),
                    "quality": _field("enum", choices=["Fast (half res)", "Standard"], default="Standard"),
                    "seed": _field("int", default=-1), "enhance": _field("bool", default=True),
                    **({"inputs": _field("list", item_type="image_asset_id", required=True, min_items=1, max_items=1)} if key == "animate" else {})}}
                  for key in ("generate", "animate")},
        "swap": {"swap": {"params": {"inputs": _field("list", item_type="asset_id", required=True, min_items=2, max_items=2),
                    "target": _field("string", default="person", max_length=100),
                    "length": _field("enum", choices=["2 s", "4 s", "6 s"], default="4 s"),
                    "prompt": _field("string", max_length=1000)}}},
        "objects": {"from_image": {"params": {"inputs": _field("list", item_type="image_asset_id", required=True, min_items=1, max_items=1),
                    "name": _field("string"), "engine": _field("enum", choices=["hunyuan", "trellis"], default="hunyuan"),
                    "texture": _field("enum", choices=["supratex", "default", "none"], default="supratex")}},
                    "from_views": {"params": {"views": _field("object", required=True, keys=["front", "left", "back", "right"]),
                    "name": _field("string"), "texture": _field("bool", default=True), "fast": _field("bool", default=False)}},
                    "retexture": {"params": {"inputs": _field("list", item_type="asset_id", required=True, min_items=2, max_items=2),
                    "name": _field("string")}}},
        "characters": {
            "from_sheet": {"params": {"inputs": _field("list", item_type="image_asset_id", required=True, min_items=1, max_items=1),
                "name": _field("string", max_length=60), "engine": _field("enum", choices=["auto", "pixal3d", "multiview"], default="auto"),
                "styles": _field("list", item_type="enum", choices=["hybrid", "inferred", "projection"], default=["hybrid"]),
                "pose": _field("enum", choices=["drawn", "apose", "apose_view"], default="apose"),
                "keep": _field("string", max_length=500), "posed": _field("bool"),
                "view": _field("enum", choices=["threequarter"]), "view_yaw": _field("number"),
                "hands": _field("object"), "texture": _field("enum", choices=["native", "supratex"], default="native"),
                "humanoid": _field("bool")}},
            "analyze": {"params": {"inputs": _field("list", item_type="image_asset_id", required=True, min_items=1, max_items=1)}},
            "redraw": {"params": {"inputs": _field("list", item_type="image_asset_id", required=True, min_items=1, max_items=1),
                "target": _field("enum", required=True, choices=["apose_view", "apose_four", "threequarter"]),
                "labels": _field("object", values=["front", "left", "back", "right", "skip"]),
                "keep": _field("string", max_length=500), "name": _field("string", max_length=60)}},
            "autorig": {"params": {"inputs": _field("list", item_type="mesh_asset_id", required=True, min_items=1, max_items=1),
                "turn": _field("enum", choices=[0, 90, 180, 270]), "humanoid": _field("bool")}},
            "rig_markers": {"params": {"inputs": _field("list", item_type="mesh_asset_id", required=True, min_items=1, max_items=1),
                "markers": _field("object", required=True, keys=["chin", "groin", "LeftElbow", "RightElbow", "LeftWrist", "RightWrist", "LeftKnee", "RightKnee"]),
                "humanoid": _field("bool")}},
            "export_clips": {"params": {"inputs": _field("list", item_type="mesh_asset_id", required=True, min_items=1, max_items=1),
                "clips": _field("list", item_type="mixamo_clip_id", required=True, min_items=1, max_items=50)}},
            "after_pose_review": {"params": {}, "internal": True}},
        "demo": {"make_text": {"params": {"text": _field("string", required=True, max_length=2000),
                     "inputs": _field("list", item_type="asset_id")}},
                 "make_text_ask": {"params": {"text": _field("string", required=True, max_length=2000),
                     "inputs": _field("list", item_type="asset_id")}},
                 "make_text_done": {"params": {}, "internal": True}},
        "chat": {"talk": {"params": {}, "job": False, "endpoint": "POST /api/chat"}},
        "scenes": {"export": {"params": {}, "endpoint": "POST /api/scenes/{id}/export"}},
    }
    result = {}
    for entry in catalog:
        actions = {}
        for action in entry["actions"]:
            item = dict(specs.get(entry["id"], {}).get(action["id"], {}))
            item.setdefault("params", {})
            item.update({"label": action.get("label", action["id"]),
                         "input_kinds": action.get("input_kinds", []),
                         "output_kind": action.get("output_kind")})
            actions[action["id"]] = item
        result[entry["id"]] = {"title": entry["title"], "runnable": entry["runnable"],
                               "reason": entry["reason"], "actions": actions}
    return {"modules": result}
