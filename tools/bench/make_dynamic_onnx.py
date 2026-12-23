"""Make a batch-dynamic copy of an Ultralytics YOLO11 ONNX exported with ``dynamic=False`` (PERF-10).

``best.onnx`` is exported with a fixed batch of 1 and the repo has no ``.pt``. The graph is
batch-agnostic except for the constant shapes of its ``Reshape`` nodes, which carry a literal ``1``
in front (attention block, detect head, DFL). Replacing that leading ``1`` with ``0`` (= "copy the
input's dim", ONNX ``Reshape`` with ``allowzero=0``) and giving the input/output a symbolic batch
dimension yields a graph that accepts any N. The original file is not touched.

    python tools/bench/make_dynamic_onnx.py CameraServer/app/models/Yolo/best.onnx \
        CameraServer/app/models/Yolo/best_dynamic.onnx
"""
from __future__ import annotations

import argparse

import numpy as np
import onnx
from onnx import numpy_helper


def make_dynamic(model: onnx.ModelProto, batch_name: str = "batch") -> tuple[onnx.ModelProto, int]:
    """Edit ``model`` in place and return it with the number of patched Reshape shapes."""
    graph = model.graph
    consts = {}
    for node in graph.node:
        if node.op_type == "Constant" and node.attribute and node.attribute[0].t.dims:
            consts[node.output[0]] = node.attribute[0].t
    for init in graph.initializer:
        consts[init.name] = init

    patched: set[str] = set()
    for node in graph.node:
        if node.op_type != "Reshape":
            continue
        name = node.input[1]
        if name in patched:
            continue
        tensor = consts.get(name)
        if tensor is None:
            raise ValueError(f"Reshape {node.name}: shape input {name} is not a constant")
        shape = numpy_helper.to_array(tensor).copy()
        if shape[0] != 1:
            raise ValueError(f"Reshape {node.name}: unexpected leading dim {shape[0]} in {shape.tolist()}")
        shape[0] = 0  # copy the batch dim from the input
        tensor.CopyFrom(numpy_helper.from_array(shape.astype(np.int64), name=tensor.name))
        patched.add(name)

    for value in list(graph.input) + list(graph.output):
        value.type.tensor_type.shape.dim[0].dim_param = batch_name
    del graph.value_info[:]  # stale static shapes of intermediates
    for prop in model.metadata_props:
        if prop.key == "batch":
            prop.value = "1"  # Ultralytics reads this as the default batch only
    return model, len(patched)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("src")
    parser.add_argument("dst")
    args = parser.parse_args()
    model, count = make_dynamic(onnx.load(args.src))
    onnx.checker.check_model(model)
    onnx.save(model, args.dst)
    print(f"patched {count} Reshape shapes; saved {args.dst}")


if __name__ == "__main__":
    main()
