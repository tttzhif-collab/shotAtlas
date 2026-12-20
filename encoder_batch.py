"""Opt-in image-only Qwen3-VL embedding extension for ShotAtlas.

The caller supplies its current model, processor and mlx.core module. Importing
this module does not import MLX, load weights, open an index or start a worker.
"""
from collections import defaultdict
from pathlib import Path
from threading import Lock
import math
import os

import numpy as np
from PIL import Image


PROMPT = (
    "<|im_start|>system\nRepresent the user input.<|im_end|>\n<|im_start|>user\n"
    "<|vision_start|><|image_pad|><|vision_end|>"
    "<|im_end|>\n<|im_start|>assistant\n"
)
DIM = 2048
MAX_REQUEST = 12
MAX_SOURCE_PIXELS = 8_000_000  # index thumbnails only
MAX_ROWS = 4
PATCH_BUDGET = 1536
TOKEN_BUDGET = 512


class IncompatibleBatch(ValueError):
    """The worker must reject the entire request and leave the index unchanged."""


def _require(ok, why):
    if not ok:
        raise IncompatibleBatch(why)


def _thumbnail(item):
    def copy_rgb(im):
        _require(0 < im.width*im.height <= MAX_SOURCE_PIXELS, "仅支持索引缩略图")
        rgb = im.convert("RGB")
        rgb.thumbnail((288, 320))
        return rgb
    if isinstance(item, Image.Image):
        return copy_rgb(item)
    _require(isinstance(item, (str, os.PathLike)), "请提供本机图片")
    with Image.open(Path(item)) as im:
        return copy_rgb(im)


def valid_rows(rows, count):
    """Check expected dimensions, finiteness and magnitude before any cache write."""
    data = np.asarray(rows, dtype=np.float32)
    _require(data.shape == (count, DIM), "向量行数或维度不符")
    _require(np.isfinite(data).all(), "检测到非有限数值")
    _require(np.all(np.abs(np.linalg.norm(data, axis=1)-1) < .01), "向量未归一化")
    return data


def valid_wire_rows(rows, count):
    _require(isinstance(rows, (tuple, list)) and len(rows) == count and count > 0,
             "编码结果数量不符")
    _require(all(isinstance(row, bytes) and len(row) == DIM*2 for row in rows),
             "向量二进制长度有误")
    valid_rows(np.frombuffer(b"".join(rows), dtype="<f2").reshape(count, DIM), count)
    return rows


def checked_chunks(items, request_images, sha256, size=2):
    """Yield verified (url,digest,bytes) groups for the existing pictures table.

    items is an iterable of (url, path, original_digest). Supply previously
    uncached entries only. request_images must return one unwrapped byte row
    per path. Commit each yielded group in a single caller-managed transaction.
    """
    _require(isinstance(size,int) and 1 <= size <= MAX_REQUEST,"分组大小超出范围")
    from itertools import islice
    source = iter(items)
    while group := list(islice(source, size)):
        paths = [str(p) for _,p,_ in group]
        data = valid_wire_rows(request_images(paths), len(paths))
        _require(all(sha256(p) == original for _,p,original in group), "编码时证据图已改变")
        yield [(url, digest, row) for (url,_,digest),row in zip(group,data)]


class ImageBatcher:
    """One independent text row and one still image per sample.

    Default to single-row operation. Only raise batch_size after local parity
    and peak-memory checks. Serialize with the owning worker's text requests.
    """
    def __init__(self, model, processor, mx, *, batch_size=1):
        _require(type(batch_size) is int and 1 <= batch_size <= MAX_ROWS, "批量须在 1–4 之间")
        self.model, self.processor, self.mx = model, processor, mx
        self.batch_size = batch_size
        self._lock = Lock()
        self.last_batches = []
        ip = processor.image_processor
        cfg = model.config
        vc = cfg.vision_config
        self.merge = int(ip.merge_size)
        self.patch = int(ip.patch_size)
        self.stride = self.patch * self.merge
        self.patch_dim = 3 * int(ip.temporal_patch_size) * self.patch**2
        self.img_id = int(processor.image_token_id)
        self.start_id = int(processor.vision_start_token_id)
        self.end_id = int(processor.vision_end_token_id)
        _require(self.merge > 0 and self.patch > 0 and vc.in_channels == 3
                 and vc.temporal_patch_size == ip.temporal_patch_size
                 and vc.patch_size == self.patch and vc.spatial_merge_size == self.merge,
                 "视觉模型和图片处理器的网格配置不同")
        _require(self.img_id == cfg.image_token_id == cfg.image_token_index and
                 self.start_id == cfg.vision_start_token_id and self.end_id == cfg.vision_end_token_id,
                 "处理器和模型视觉标记不一致")

    def _grid(self, img):
        # Ask the local processor for its actual checkpoint-dependent resize,
        # then re-check the returned grid on every forward call.
        h,w = self.processor.image_processor._resolved_size(
            img.height, img.width, factor=self.stride
        )
        _require(h > 0 and w > 0 and h % self.stride == w % self.stride == 0,
                 "不支持当前视觉网格")
        return (1, int(h // self.patch), int(w // self.patch))

    def _validate(self, pack, grid, n):
        arrays = ("input_ids", "attention_mask", "image_grid_thw", "pixel_values")
        _require(all(k in pack for k in arrays), "缺少编码输入")
        ids = np.asarray(pack["input_ids"])
        masks = np.asarray(pack["attention_mask"])
        grids = np.asarray(pack["image_grid_thw"])
        patches = math.prod(grid)
        tokens = patches // self.merge**2
        _require(grids.shape == (n, 3) and np.all(grids == np.asarray(grid)),
                 "视觉网格不一致或图片数不符")
        _require(tuple(pack["pixel_values"].shape) == (n*patches, self.patch_dim),
                 "像素补丁和网格不匹配")
        _require(ids.ndim == 2 and ids.shape[0] == n and ids.size <= TOKEN_BUDGET,
                 "文本行数或 token 预算不符")
        _require(masks.shape == ids.shape and np.all(masks == 1) and np.all(ids == ids[:1]),
                 "只支持等长且未补齐的空配文行")
        row = ids[0]
        start = np.flatnonzero(row == self.start_id)
        stop = np.flatnonzero(row == self.end_id)
        _require(len(start) == len(stop) == 1 and stop[0]-start[0]-1 == tokens
                 and np.count_nonzero(row == self.img_id) == tokens
                 and np.all(row[start[0]+1:stop[0]] == self.img_id)
                 and not np.any(row == self.model.config.video_token_id),
                 "每行必须恰好包含一张完整图片")
        return ids.shape[1]

    def _forward(self, images, grid):
        n = len(images)
        # Nest groups rather than concatenating several images into one prompt.
        pack = self.processor(text=[PROMPT]*n, images=[[im] for im in images],
                              return_tensors="np")
        length = self._validate(pack, grid, n)
        mx = self.mx
        kwargs = {k:mx.array(pack[k]) for k in
                  ("input_ids","attention_mask","pixel_values","image_grid_thw")}
        kwargs["pixel_values"] = kwargs["pixel_values"].astype(mx.bfloat16)
        # Keep the native vision tower's cu_seqlens splits. Never merge images by
        # inventing a larger grid or by treating a batch as one video sequence.
        language = self.model.language_model
        language._position_ids = language._rope_deltas = None
        try:
            encoded = self.model(**kwargs).text_embeds
            result = valid_rows(np.array(encoded.astype(mx.float32)), n)
            self.last_batches.append((n,grid,length))
            return result
        finally:
            language._position_ids = language._rope_deltas = None

    def encode(self, images):
        _require(isinstance(images,(tuple,list)) and 0 < len(images) <= MAX_REQUEST,
                 "请分组提交 1–12 张本机索引图片")
        with self._lock:
            self.last_batches = []
            groups = defaultdict(list)
            thumbs = []
            output = np.empty((len(images),DIM),dtype=np.float32)
            try:
                for i,item in enumerate(images):
                    thumb = _thumbnail(item)
                    thumbs.append(thumb)
                    # Exact thumbnail size as well as resolved grid. Portrait and
                    # landscape must stay separate even at equal patch counts.
                    groups[(thumb.size,self._grid(thumb))].append(i)
                for (_,grid),indices in groups.items():
                    patches = math.prod(grid)
                    # 48 is a conservative allowance for this fixed prompt.
                    # The actual packed token count is independently verified.
                    estimate = patches//self.merge**2+48
                    limit = min(self.batch_size,PATCH_BUDGET//patches,TOKEN_BUDGET//estimate)
                    _require(limit > 0,"单张图片超出批量预算，改用原单张路径")
                    for i in range(0,len(indices),limit):
                        sub = indices[i:i+limit]
                        result = self._forward([thumbs[k] for k in sub],grid)
                        output[sub] = result
                        self.mx.clear_cache()
                return valid_rows(output,len(images))
            finally:
                for thumb in thumbs:
                    thumb.close()
                self.mx.clear_cache()

    def request(self, req):
        """A new request type. Never route captions or mixed media into this path."""
        _require(isinstance(req,dict) and set(req) == {"images"},"批图请求只接受 images 字段")
        return self.encode(req["images"])
