"""把 yolov8n.onnx（固定 640）改成固定 320 版本：重建 anchor/stride 常量。"""
import cv2
import numpy as np
import onnx
from onnx import numpy_helper

SRC = r"C:\Users\Admin\WorkBuddy\2026-12-07-21-05-40\models\yolov8n.onnx"
DST = r"C:\Users\Admin\WorkBuddy\2026-12-07-21-05-40\models\yolov8n320.onnx"
S = 320
STRIDES = (8, 16, 32)
N = sum((S // s) ** 2 for s in STRIDES)


def anchors(size):
    xs, ys, st = [], [], []
    for s in STRIDES:
        n = size // s
        for y in range(n):
            for x in range(n):
                xs.append(x + 0.5)
                ys.append(y + 0.5)
                st.append(float(s))
    return (np.array([xs, ys], np.float32).reshape(1, 2, -1),
            np.array(st, np.float32).reshape(1, -1))


m = onnx.load(SRC)
g = m.graph
ap, stride = anchors(S)

for inp in g.input:
    d = inp.type.tensor_type.shape.dim
    d[2].dim_value = S
    d[3].dim_value = S
for out in g.output:
    out.type.tensor_type.shape.dim[2].dim_value = N

done = set()
for i, init in enumerate(g.initializer):
    a = numpy_helper.to_array(init)
    if a.shape == (1, 2, 8400):
        g.initializer[i].CopyFrom(numpy_helper.from_array(ap, init.name))
        done.add("anchor:" + init.name)
    elif a.shape == (1, 8400):
        g.initializer[i].CopyFrom(numpy_helper.from_array(stride, init.name))
        done.add("stride:" + init.name)
    elif a.dtype.kind in "iu" and a.size <= 8 and 8400 in a.ravel().tolist():
        new = np.array([N if v == 8400 else v for v in a.ravel().tolist()], a.dtype).reshape(a.shape)
        g.initializer[i].CopyFrom(numpy_helper.from_array(new, init.name))
        done.add("shape:" + init.name + " " + str(a.ravel().tolist()) + "->" + str(new.ravel().tolist()))

for x in sorted(done):
    print(" ", x)
del g.value_info[:]
onnx.checker.check_model(m)
onnx.shape_inference.infer_shapes(m)
onnx.save(m, DST)
print("保存", DST, "网格数", N)


def infer(path, size, img):
    s = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    h0, w0 = img.shape[:2]
    r = min(size / h0, size / w0)
    nh, nw = int(round(h0 * r)), int(round(w0 * r))
    canvas = np.full((size, size, 3), 114, np.uint8)
    top, left = (size - nh) // 2, (size - nw) // 2
    canvas[top:top + nh, left:left + nw] = cv2.resize(img, (nw, nh))
    x = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
    import time
    t0 = time.time()
    o = s.run(None, {s.get_inputs()[0].name: x})[0]
    return o, (time.time() - t0) * 1000


import onnxruntime as ort

img = cv2.imread(r"C:\Users\Admin\WorkBuddy\2026-12-07-21-05-40\models\_test.jpg")
if img is None:
    img = np.random.randint(0, 255, (720, 1280, 3), np.uint8)
    print("（用随机图）")
for p, sz in ((SRC, 640), (DST, 320)):
    o, ms = infer(p, sz, img)
    sc = o[:, 4:, :].max()
    cls = o[:, 4:, :].argmax()
    print("%-12s 输出 %-16s score=%.3f cls=%d  %.0fms(本机)" % (
        p.split("\\")[-1], o.shape, sc, cls, ms))
