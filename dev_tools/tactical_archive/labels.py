"""Small Chinese label crops, shared by the live adapter and offline guide review."""

from functools import cache

import cv2
import onnxruntime as ort
from pponnxcr.rec import TextRecognizer
from pponnxcr.rec.rec_decoder import CTCLabelDecode
from pponnxcr.utility import get_character_dict, get_model_data


class _LabelReader(TextRecognizer):
    # The default ONNX worker pool competes with the emulator's ADB transport.
    def __init__(self):
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        self.predictor = ort.InferenceSession(get_model_data('zhs', 'rec'), options,
                                             providers=['CPUExecutionProvider'])
        self.input_tensor = self.predictor.get_inputs()[0]
        self.output_tensors = None
        self.rec_image_shape = [3, 48, 320]
        self.rec_batch_num = 1
        self.postprocess_op = CTCLabelDecode(character_dict=get_character_dict('zhs'))


@cache
def _recognizer():
    return _LabelReader()


def read_label(image, rect):
    x, y, right, bottom = rect
    results, _ = _recognizer()([cv2.cvtColor(image[y:bottom, x:right], cv2.COLOR_RGB2BGR)])
    text, score = results[0]
    return text.replace(' ', '') if score >= .8 else ''


def label(image, rect, *expected):
    return read_label(image, rect) in expected
