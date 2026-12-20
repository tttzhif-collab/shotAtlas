"""An offline linear adapter calibrated on previous shoots.
Used for rank and peak placement only, never as product or safety proof.
"""
import functools
from pathlib import Path
import numpy as np
MODEL=Path(__file__).resolve().parent/'runtime/models/action-alignment.npz'
@functools.lru_cache(maxsize=1)
def load():
    if not MODEL.is_file():return None
    with np.load(MODEL,allow_pickle=False) as npz:
        mu,l,r=(npz[k].astype('f') for k in ('mean','left','right'))
        if mu.shape!=(2048,) or l.shape[0]!=2048 or r.shape!=(l.shape[1],2048):return None
        return mu,l,r
def projected(z):
    model=load()
    if model is None:return None
    mu,l,r=model
    v=(z-mu)@l@r
    return v/max(1.,float(np.linalg.norm(v))/.5)
