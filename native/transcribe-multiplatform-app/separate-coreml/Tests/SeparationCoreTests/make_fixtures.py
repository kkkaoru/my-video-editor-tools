#!/usr/bin/env python3
"""Prints the tiny Core ML models CoreMLWindowModelTests holds, as base64. Needs coremltools."""

import base64

from coremltools.models import datatypes
from coremltools.models.neural_network import NeuralNetworkBuilder
from coremltools.proto import FeatureTypes_pb2

SAMPLES = 32


def model(input_shape, output_shape, expand=True):
    builder = NeuralNetworkBuilder(
        [("wave", datatypes.Array(*input_shape))],
        [("tracks", datatypes.Array(*output_shape))],
        disable_rank5_shape_mapping=True,
    )
    each = "wave"
    if expand:
        builder.add_expand_dims("expand", "wave", "expanded", axes=[0])
        each = "expanded"
    builder.add_concat_nd("twice", [each, each], "tracks", axis=0)
    spec = builder.spec
    float32 = FeatureTypes_pb2.ArrayFeatureType.FLOAT32
    spec.description.input[0].type.multiArrayType.dataType = float32
    spec.description.output[0].type.multiArrayType.dataType = float32
    return base64.b64encode(spec.SerializeToString()).decode()


print("twoTracks", model((1, SAMPLES), (2, 1, SAMPLES)))
print("wrongInput", model((SAMPLES,), (2, SAMPLES)))
print("wrongOutput", model((1, SAMPLES), (2, SAMPLES), expand=False))


def package(sizes):
    """A multi-function ML program, one function `s<N>` per size, as its two files (coremltools
    8+)."""
    import os
    import tempfile

    import coremltools as ct
    import numpy as np
    from coremltools.converters.mil import Builder as mb

    folder = tempfile.mkdtemp()
    descriptor = ct.utils.MultiFunctionDescriptor()
    for index, size in enumerate(sizes):

        @mb.program(input_specs=[mb.TensorSpec(shape=(1, size))], opset_version=ct.target.macOS15)
        def program(wave):
            expanded = mb.expand_dims(x=wave, axes=[0])
            return mb.concat(
                values=[expanded, mb.mul(x=expanded, y=np.float32(-1))], axis=0, name="tracks"
            )

        path = os.path.join(folder, f"{index}.mlpackage")
        ct.convert(program, convert_to="mlprogram", minimum_deployment_target=ct.target.macOS15,
                   compute_precision=ct.precision.FLOAT32).save(path)  # fmt: skip
        descriptor.add_function(path, src_function_name="main", target_function_name=f"s{index}")
    descriptor.default_function_name = "s0"
    target = os.path.join(folder, "multi.mlpackage")
    ct.utils.save_multifunction(descriptor, target)
    files = ("Manifest.json", "Data/com.apple.CoreML/model.mlmodel")
    return [
        base64.b64encode(open(os.path.join(target, name), "rb").read()).decode() for name in files
    ]


print("lengths", package((24, SAMPLES)))
print("sameLength", package((SAMPLES, SAMPLES)))
