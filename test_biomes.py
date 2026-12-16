import os, importlib.machinery, tempfile
from pathlib import Path
from PIL import Image
os.environ.setdefault('APPDATA','/tmp')
os.environ.setdefault('LOCALAPPDATA','/tmp')
m=importlib.machinery.SourceFileLoader('mapmaker',str(Path(__file__).with_name('MapMaker.pyw'))).load_module()

# All five colors remain unchanged and near-misses become exact colors.
colors=[c for _, c in m.BIOME_PALETTE]
for c in colors:
    out,s,u=m.normalize_biome_colors(Image.new('RGBA',(2,2),c))
    assert out.getpixel((0,0)) == c and (s,u)==(0,0), c
for c in colors:
    altered=(c[0],max(0,c[1]-7),min(255,c[2]+7),255)
    out,s,u=m.normalize_biome_colors(Image.new('RGBA',(2,2),altered))
    assert out.getpixel((0,0)) == c, (c,altered,out.getpixel((0,0)))
for unknown in [(123,111,100,255),(0,0,0,255),(10,10,10,0)]:
    out,s,u=m.normalize_biome_colors(Image.new('RGBA',(2,2),unknown))
    assert out.getpixel((0,0)) == m.FOREST and u==4

# Mixed map cannot be downsized arbitrarily; preserve the previous size rule.
try:
    mixed=Image.new('RGBA',(1024,1024),colors[0]);mixed.putpixel((30,30),colors[1]);m.prepare_biomes(mixed,8192,'test.png')
    raise AssertionError('mixed small map erroneously accepted')
except ValueError as e:
    assert '8192 × 8192' in str(e)

# An arbitrary-size uniform map remains accepted.
assert m.prepare_biomes(Image.new('RGBA',(1024,1024),colors[0]),8192,'solid.png').getpixel((0,0))==m.FOREST

# 8192 pixels remain correctly oriented after world layer conversion.
with tempfile.TemporaryDirectory() as tmp:
    src=Path(tmp)/'map.png'; dst=Path(tmp)/'biomes.rgba'
    im=Image.new('RGBA',(8192,8192),colors[0])
    im.paste(colors[1],(0,0,8192,4096)) # north is wasteland
    im.paste((255,170,2,255),(4000,4000,8000,8000)) # near burnt forest
    im.paste((30,30,30,255),(3000,3000,4000,4000)) # unknown -> forest
    im.save(src, compress_level=1)
    del im
    report=[]
    m.prepare_layer(src,dst,8192,report)
    assert dst.stat().st_size == 1024*1024*4, dst.stat().st_size
    with dst.open('rb') as f:
        data=f.read()
    def px(x,y):
        return tuple(data[(y*1024+x)*4:(y*1024+x+1)*4])
    assert px(0,0) == colors[0], ('south should be forest', px(0,0))
    assert px(0,1023) == colors[1], ('north should be wasteland',px(0,1023))
    assert px(800,250)==colors[4], ('near burnt forest', px(800,250))
    assert px(400,600)==m.FOREST, ('unknown becomes forest',px(400,600))
    assert 'unknown pixels replaced with Forest' in report[0]
    print('8192 x 8192 test:',report[0])
print('ALL TESTS PASSED')
