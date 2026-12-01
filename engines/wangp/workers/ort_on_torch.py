"""Run ONNX models on the GPU through PyTorch when onnxruntime has no GPU provider (AMD/ROCm boxes).

WanGP's pose preprocessing (Wan Animate "P" guide: YOLOX person detector + DWPose keypoints) asks onnxruntime
for CUDAExecutionProvider. On em680 onnxruntime is CPU-only, so it silently falls back to the CPU and the
pose step crawls. torch already has the GPU there (ROCm), so `install()` swaps onnxruntime.InferenceSession
for one that converts the model with onnx2torch and runs it on torch's device, but only when:
  - the session asked for CUDA and onnxruntime can't provide it, and
  - torch sees a GPU.
Everything else (CPU-only sessions such as rembg, boxes with onnxruntime-gpu) keeps the real onnxruntime.

Use: import this module and call install() before the code that creates the sessions. Needs `onnx2torch`
in the venv (pure Python). MEDIA_STUDIO_ORT_TORCH=0 turns it off.
"""
import os
from types import SimpleNamespace

_installed = False


class TorchOnnxSession:
    """The part of onnxruntime.InferenceSession that WanGP's pose code uses: get_inputs, get_outputs, run."""

    def __init__(self, path_or_bytes, device=None):
        import onnx
        import torch
        from onnx2torch import convert

        model = onnx.load(path_or_bytes) if isinstance(path_or_bytes, (str, os.PathLike)) else onnx.load_from_string(path_or_bytes)
        _constants_to_initializers(model)
        initializers = {item.name for item in model.graph.initializer}

        def shape(value):
            return [dim.dim_value if dim.HasField("dim_value") else (dim.dim_param or None)
                    for dim in value.type.tensor_type.shape.dim]

        self._inputs = [SimpleNamespace(name=item.name, shape=shape(item),
                                        dtype=onnx.helper.tensor_dtype_to_np_dtype(item.type.tensor_type.elem_type))
                        for item in model.graph.input if item.name not in initializers]
        self._outputs = [SimpleNamespace(name=item.name, shape=shape(item)) for item in model.graph.output]
        self.device = torch.device(device or "cuda")
        self.net = convert(model).eval().to(self.device)

    def get_inputs(self):
        return self._inputs

    def get_outputs(self):
        return self._outputs

    def get_providers(self):
        return ["TorchExecutionProvider"]

    def run(self, output_names, input_feed, run_options=None):
        import numpy as np
        import torch

        # cast to the model's declared input type, as onnxruntime would (the pose code feeds float64)
        feeds = [torch.from_numpy(np.ascontiguousarray(np.asarray(input_feed[item.name], dtype=item.dtype))).to(self.device)
                 for item in self._inputs]
        with torch.inference_mode():
            out = self.net(*feeds)
        out = list(out) if isinstance(out, (tuple, list)) else [out]
        arrays = {item.name: value.float().cpu().numpy() for item, value in zip(self._outputs, out)}
        names = output_names or [item.name for item in self._outputs]
        return [arrays[name] for name in names]


def _constants_to_initializers(model):
    """Constant nodes become initializers: onnx2torch can't read a Clip's min/max (or similar) from a node
    output, only from an initializer; it also reads an omitted optional input ("") as a name."""
    from onnx import numpy_helper

    keep = []
    for node in model.graph.node:
        while node.input and node.input[-1] == "":   # an omitted optional input (DWPose's Clip has max="")
            node.input.pop()
        value = next((attr for attr in node.attribute if attr.name == "value"), None) if node.op_type == "Constant" else None
        if value is None:
            keep.append(node)
            continue
        tensor = numpy_helper.from_array(numpy_helper.to_array(value.t), node.output[0])
        model.graph.initializer.append(tensor)
    # An Identity of an initializer is that initializer under another name (DWPose's second Clip min).
    inits = {item.name: item for item in model.graph.initializer}
    graph_outputs = {item.name for item in model.graph.output}
    final = []
    for node in keep:
        if node.op_type == "Identity" and node.input[0] in inits and node.output[0] not in graph_outputs:
            tensor = numpy_helper.from_array(numpy_helper.to_array(inits[node.input[0]]), node.output[0])
            model.graph.initializer.append(tensor)
            continue
        final.append(node)
    del model.graph.node[:]
    model.graph.node.extend(final)


def _wants_gpu(providers):
    for provider in providers or []:
        name = provider[0] if isinstance(provider, (tuple, list)) else provider
        if name in ("CUDAExecutionProvider", "ROCMExecutionProvider", "MIGraphXExecutionProvider"):
            return True
    return False


def install():
    """Patch onnxruntime.InferenceSession if this box needs it. Returns True when the torch path is active."""
    global _installed
    if _installed:
        return True
    if os.environ.get("MEDIA_STUDIO_ORT_TORCH", "1") == "0":
        return False
    import onnxruntime as ort
    import torch

    gpu_providers = {"CUDAExecutionProvider", "ROCMExecutionProvider", "MIGraphXExecutionProvider"}
    if gpu_providers & set(ort.get_available_providers()) or not torch.cuda.is_available():
        return False
    real = ort.InferenceSession

    def session(path_or_bytes, sess_options=None, providers=None, *args, **kwargs):
        if _wants_gpu(providers):
            return TorchOnnxSession(path_or_bytes)
        return real(path_or_bytes, sess_options, providers, *args, **kwargs)

    ort.InferenceSession = session
    _installed = True
    print("[ort_on_torch] onnxruntime has no GPU provider: GPU ONNX sessions run through torch", flush=True)
    return True
