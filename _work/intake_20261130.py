import json,os,glob,hashlib,shutil
R='PHOTOS/'; D=R+'0-DROP/'
def h(p):
    s=hashlib.sha256()
    with open(p,'rb') as f:
        for b in iter(lambda:f.read(1<<20),b''): s.update(b)
    return s.hexdigest()
# slug, title, style, industry, [(ts, role, alt)]
P=[
('farmakeio-outsourcing','FarmaKeio 5038 Outsourcing box','two-piece','pharmaceutical',[('194934772','hero','FarmaKeio 5038 Outsourcing light blue box, straight-on view.')]),
('colorful-pattern-lid-navy-box','Navy box with colorful geometric lid','two-piece','retail-gift',[('195102351','hero','Navy box with colorful geometric pattern lid, three-quarter view.')]),
('teas-v-exam-flashcards','TEAS V Exam flashcard study system box','two-piece','other',[('195240276','hero','TEAS V Exam flashcard box, three-quarter view.'),('195234693','front','TEAS V Exam flashcard box, straight-on view.')]),
('martas-legacy-francine-rivers','Marta\'s Legacy gift collection (Francine Rivers)','slipcase-drawer','other',[('195418728','hero','Marta\'s Legacy gift collection slipcase by Francine Rivers.')]),
('performix-sst','Performix SST supplement carton','two-piece','health-beauty',[('195539317','hero','Performix SST supplement carton, front view.')]),
('cintas-red-gift-box','Cintas red gift box with white ribbon','slipcase-drawer','retail-gift',[('200406540','hero','Cintas red gift box with white ribbon, front view.'),('200709389','open','Cintas red gift box with the drawer slid open.'),('200643374',None,'')]),
('romancing-the-70s-box','Romancing the 70s book-style box','book-style','other',[('200746083','hero','Romancing the 70s book-style box.')]),
('teen-years-memory-box','Teen Years book-style memory box','book-style','retail-gift',[('200858954','hero','Teen Years book-style memory box opened.')]),
('new-orleans-patterned-box','New Orleans patterned box','two-piece','retail-gift',[('200948281','hero','New Orleans patterned box with lid on.')]),
('buffalo-trace-bourbon-chocolates','Buffalo Trace Kentucky Bourbon Chocolates box','two-piece','chocolates',[('202045450','hero','Buffalo Trace Kentucky Bourbon Chocolates box.')]),
('the-candle-lab-box','The Candle Lab kraft box with black lid box','two-piece','retail-gift',[('202244059','hero','The Candle Lab kraft box beside the black box.')]),
('jim-beam-bourbon-ball-chocolates','Jim Beam Bourbon Ball Chocolates box','two-piece','chocolates',[('202330595','hero','Jim Beam Bourbon Ball Chocolates box with ribbon.')]),
('storywise-box','Storywise box with lid tilted open','two-piece','retail-gift',[('202431110','hero','Storywise box with lid tilted open.')]),
('keeneland-breeze-truffles','Keeneland Breeze cocktail chocolate truffles box','two-piece','chocolates',[('202517067','hero','Keeneland Breeze cocktail chocolate truffles box.')]),
('performix-super-t','Performix Super T supplement carton','two-piece','health-beauty',[('202611807','hero','Performix Super T supplement carton, front view.')]),
('performix-iridium','Performix Iridium supplement carton','two-piece','health-beauty',[('202653457','hero','Performix Iridium supplement carton, three-quarter view.')]),
('rocksbox-floral','Rocksbox floral gift box','two-piece','retail-gift',[('202750171','hero','Rocksbox floral gift box.')]),
('black-checkered-two-piece-box','Black checkered two-piece box with logo lid','two-piece','retail-gift',[('202841296','hero','Black checkered two-piece box with its logo lid beside it.'),('202932738','open','Black checkered two-piece box base and lid side by side.')]),
('rocksbox-pink-yellow','Rocksbox pink and yellow gift box','two-piece','retail-gift',[('203028062','hero','Rocksbox pink and yellow gift box.')]),
('happy-holidays-snowflake-box','Happy Holidays snowflake box','two-piece','retail-gift',[('203115867','hero','Happy Holidays snowflake gift box.')]),
('rocksbox-monstera','Rocksbox monstera leaf gift box','two-piece','retail-gift',[('203136780','hero','Rocksbox monstera leaf gift box.')]),
('marines-new-testament','The Marine\'s New Testament slipcase','slipcase-drawer','religious-publishing',[('203218388','hero','The Marine\'s New Testament slipcase.')]),
('pure-madness-chocolate','Pure Madness Chocolate black box','two-piece','chocolates',[('203454869','hero','Pure Madness Chocolate black box.')]),
]
log=[]
for slug,title,style,ind,ph in P:
    assert not os.path.exists(f'{R}1-ORIGINALS/{slug}') and not os.path.exists(f'_work/meta/{slug}.json'), slug
    os.makedirs(f'{R}1-ORIGINALS/{slug}')
    photos=[]
    for ts,role,alt in ph:
        src=glob.glob(f'{D}PXL_20261125_{ts}*.jpg'); assert len(src)==1,(ts,src); src=src[0]
        name=os.path.basename(src); before=h(src)
        dst=f'{R}1-ORIGINALS/{slug}/{name}'; shutil.copy2(src,dst); assert h(dst)==before,name
        os.rename(src,f'{R}_archive/_moved_{name}') if False else None
        e={'file':name,'role':role}
        if role: e['alt']=alt
        if role=='hero': e['wide']=True
        photos.append(e); log.append((before,f'1-ORIGINALS/{slug}/{name}'))
    json.dump({'slug':slug,'title':title,'box_style':style,'industry':ind,'finishes':[],'brand_ok':None,'notes':"Classified by Claude from the photos on 2026-11-30; not confirmed yet. Shot on the turntable.",'photos':photos},open(f'_work/meta/{slug}.json','w'),indent=1)
open('PHOTOS/_archive/intake_20261130_hashes.txt','w').write('\n'.join(f'{a}  {b}' for a,b in log))
print(len(P),len(log))
