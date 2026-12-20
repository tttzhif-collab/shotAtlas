"""Recreate ShotAtlas original accents locally. Outputs are dedicated to CC0."""
from pathlib import Path
import numpy as np, wave
for i,(name,length) in enumerate([('air',.48),('snap',.15),('rise',.78),('glass',.75),('drop',.38),('hit',.52)]):
    t=np.arange(round(48000*length))/48000.
    noise=np.random.default_rng(i).standard_normal(len(t))
    tone=lambda f:np.sin(2*np.pi*np.cumsum(np.broadcast_to(f,t.shape))/48000)
    filtered=np.convolve(noise,np.hanning(17)/8,'same')
    if i==0:x=(filtered-.55*np.roll(filtered,8))*np.sin(np.pi*t/length)**3
    if i==1:x=(.34*noise+.8*tone(2300*np.exp(-t*84)+230))*np.exp(-t*54)
    if i==2:x=(filtered+.25*tone(140*9**(t/length)))*(t/length)**2
    if i==3:x=sum(tone(f)*np.exp(-t*r) for f,r in [(1260,7),(2460,11),(3490,16)])
    if i==4:x=tone(515+1100*(1-np.exp(-t*17)))*np.exp(-t*16)
    if i==5:x=(tone(50+115*np.exp(-t*34))+.7*filtered)*np.exp(-t*8)
    x*=np.minimum(1,t/.002)*np.minimum(1,(length-t)/.025)
    with wave.open(str(Path(__file__).with_name(name+'.wav')),'wb') as w:
        w.setparams((1,2,48000,0,'NONE','NONE'))
        w.writeframes(np.array(x*23000/np.max(abs(x)),dtype='<i2').tobytes())

