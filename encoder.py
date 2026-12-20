"""Offline Qwen3-VL-Embedding worker. Reads captions and/or PIL images, no network code."""
import os,sys,json,traceback
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'runtime/vlm'))
os.environ.update(HF_HOME=str(ROOT/'data/hf'),HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',TOKENIZERS_PARALLELISM='false',OMP_NUM_THREADS='1')
model_path=ROOT/'runtime/models/qwen3-embed-2b'
def run():
    import mlx.core as mx
    import numpy as np
    from mlx_vlm.encoder_loader import load_encoder_model
    from mlx_vlm.models.qwen3_vl.processing_qwen3_vl import Qwen3VLProcessor
    from PIL import Image
    mx.set_cache_limit(160*1024**2)
    model=load_encoder_model(model_path,model_remapping={'qwen3_vl':'qwen3_vl_embedding'},lazy=True)
    processor=Qwen3VLProcessor.from_pretrained(str(model_path),local_files_only=True)
    tokenizer=processor.tokenizer
    tokenizer.padding_side='left'
    if tokenizer.pad_token_id is None:tokenizer.pad_token=tokenizer.eos_token
    def vector(texts,image=None):
        lead='<|im_start|>system\nRepresent the user input.<|im_end|>\n<|im_start|>user\n'
        tail='<|im_end|>\n<|im_start|>assistant\n'
        if image:
            img=Image.open(image).convert('RGB');img.thumbnail((288,320))
            data=processor(text=[lead+'<|vision_start|><|image_pad|><|vision_end|>'+texts[0]+tail],images=[img],return_tensors='np')
        else:
            data=tokenizer([lead+x[:400]+tail for x in texts],padding=True,return_tensors='np')
        kwargs={k:mx.array(v) for k,v in data.items() if k in ('input_ids','attention_mask','pixel_values','image_grid_thw')}
        if 'pixel_values' in kwargs:kwargs['pixel_values']=kwargs['pixel_values'].astype(mx.bfloat16)
        model.language_model._position_ids=None;model.language_model._rope_deltas=None
        output=model(**kwargs).text_embeds
        result=np.array(output.astype(mx.float32))
        mx.clear_cache()
        return result
    if len(sys.argv)>1:
        z=vector(['车内手持手机','室内教室','车里有人拿着智能手机'])
        print(z.shape,z@z.T,flush=True)
        if sys.argv[1]!='--text':
            v=vector([''],sys.argv[1]);print(v.shape,v@z.T,flush=True)
        return
    import base64
    batcher=None
    for line in sys.stdin:
        try:
            req=json.loads(line)
            if req.get('images'):
                if batcher is None:
                    from encoder_batch import ImageBatcher
                    batcher=ImageBatcher(model,processor,mx,batch_size=2)
                a=batcher.request(req)
            else:a=vector(req['texts'],req.get('image'))
            result={'rows':[base64.b64encode(x.astype('<f2').tobytes()).decode() for x in a]}
        except Exception as e:traceback.print_exc();result={'error':str(e)}
        print('@@'+json.dumps(result),flush=True)
if __name__=='__main__':run()
