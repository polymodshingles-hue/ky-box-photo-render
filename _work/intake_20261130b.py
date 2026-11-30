import json,os,glob,hashlib,shutil
R='PHOTOS/'; D=R+'0-DROP/'
def h(p):
    s=hashlib.sha256()
    with open(p,'rb') as f:
        for b in iter(lambda:f.read(1<<20),b''): s.update(b)
    return s.hexdigest()
# slug, title, style, industry, [(ts, role, alt)]
P=[
('monopoly-saints-super-bowl','Monopoly New Orleans Saints Super Bowl Champions edition','two-piece','gaming-entertainment',[('135634989','hero','Monopoly New Orleans Saints Super Bowl Champions edition box.')]),
('black-linen-box-gold-emblem','Black linen box with gold flame emblem','slipcase-drawer','religious-publishing',[('135747922','hero','Black linen box with gold flame emblem.')]),
('mark-of-the-lion-gift-collection','Mark of the Lion gift collection (Francine Rivers)','slipcase-drawer','other',[('135930276','hero','Mark of the Lion gift collection slipcase by Francine Rivers.')]),
('brown-box-bird-in-hand','Brown book-style box with bird photo','book-style','other',[('140009463','hero','Brown box with a photo of a bird in a hand.')]),
('secret-life-of-bees-anniversary','The Secret Life of Bees tenth anniversary edition box','book-style','other',[('140106718','hero','The Secret Life of Bees tenth anniversary edition.')]),
('grote-lightform-led','Grote LightForm exterior ultra thin LED lighting carton','two-piece','automotive',[('140148650','hero','Grote LightForm exterior ultra thin LED lighting carton.')]),
('brilliant-gloss-photo-paper-box','Brilliant Gloss 4x6 photo paper carton','two-piece','other',[('140259212','hero','Brilliant Gloss 4x6 photo paper carton.')]),
('cintas-first-aid-safety-box','Cintas orange first aid and safety box','two-piece','retail-gift',[('140326296','hero','Cintas orange first aid and safety box.')]),
('chocolate-favorites-disney','Chocolate Favorites Disney sugar-free chocolates box','two-piece','chocolates',[('140426238','hero','Chocolate Favorites Disney sugar-free chocolates box.')]),
('wwii-essential-collection','WWII The Essential Collection box set','slipcase-drawer','other',[('140500051','hero','WWII The Essential Collection box set.')]),
('makers-mark-bourbon-chocolates','Maker\'s Mark Bourbon Chocolates box','two-piece','chocolates',[('140534290','hero','Maker\'s Mark Bourbon Chocolates box, three-quarter view.'),('140536138','front','Maker\'s Mark Bourbon Chocolates box, straight-on view.')]),
('3m-white-black-box','3M white box with black triangle','two-piece','other',[('140614921','hero','3M white box with a black triangle.')]),
('lotr-tolkien-illustrated-box','The Lord of the Rings Tolkien illustrated box','slipcase-drawer','other',[('140730661','hero','The Lord of the Rings Tolkien illustrated slipcase.')]),
('reformation-study-bible-gray','The Reformation Study Bible gray flame slipcase','slipcase-drawer','religious-publishing',[('140753485','hero','The Reformation Study Bible gray flame slipcase, three-quarter view.'),('140817152','front','The Reformation Study Bible gray flame slipcase, straight-on view.')]),
('winfield-r7-tool','Winfield R7 Tool box','two-piece','other',[('140841071','hero','Winfield R7 Tool box.')]),
('woodford-reserve-box','Woodford Reserve box','two-piece','wine-spirits',[('140915954','hero','Woodford Reserve box.')]),
('holly-hill-bourbon-tasting-game','Holly Hill The Bourbon Tasting Game box','two-piece','gaming-entertainment',[('140952237','hero','Holly Hill The Bourbon Tasting Game box.')]),
('littmann-select-stethoscope','3M Littmann Select stethoscope box','two-piece','other',[('141027927','hero','3M Littmann Select stethoscope box.')]),
('lotr-50th-anniversary-black-box','The Lord of the Rings 50th Anniversary black box','slipcase-drawer','other',[('141345745','hero','The Lord of the Rings 50th Anniversary black box, front.'),('141356361','side','The Lord of the Rings black box with lighthouse illustration.')]),
('monopoly-pirates-caribbean','Monopoly Pirates of the Caribbean collector\'s edition','two-piece','gaming-entertainment',[('141446791','hero','Monopoly Pirates of the Caribbean collector\'s edition box.')]),
('green-box-horse-emblem','Green box with horse and jockey emblem','book-style','other',[('142124576','hero','Green box with a horse and jockey emblem.')]),
('thieves-world-box','Thieves\' World box','book-style','other',[('142232160','hero','Thieves\' World box, three-quarter view.'),('142344516','front','Thieves\' World box, straight-on view.')]),
('dentsply-xsmart-iq','Dentsply Sirona X-Smart IQ cordless motor box','two-piece','other',[('142633330','hero','Dentsply Sirona X-Smart IQ cordless motor box.')]),
('australian-rail-box','Australian Rail box','two-piece','gaming-entertainment',[('142720883','hero','Australian Rail box.')]),
('conversation-gift-box','Your Conversation Gift box with red ribbon','two-piece','retail-gift',[('142801729','hero','Your Conversation Gift box with red ribbon.')]),
('hobbit-lotr-25th-box','The Hobbit and The Lord of the Rings movie edition box set','slipcase-drawer','other',[('143033746','hero','The Hobbit and The Lord of the Rings box set, three-quarter view.'),('142952826','front','The Hobbit and The Lord of the Rings box set, front view.')]),
('scrabble-nfl-field-goal','Scrabble NFL Field Goal edition box','two-piece','gaming-entertainment',[('143114736','hero','Scrabble NFL Field Goal edition box, three-quarter view.'),('143138158','front','Scrabble NFL Field Goal edition box, straight-on view.')]),
('grote-xtl-led','Grote XTL LED lighting carton','two-piece','automotive',[('143150919','hero','Grote XTL LED lighting carton.')]),
('black-gamtec-box','Black slide box with Gamtec logo','two-piece','other',[('143245937','hero','Black slide box with Gamtec logo.')]),
('rebecca-ruth-bourbon-ball','Rebecca Ruth Bourbon Ball chocolate candy box','two-piece','chocolates',[('143329045','hero','Rebecca Ruth Bourbon Ball chocolate candy box.')]),
('guardians-of-azuma-switch','Guardians of Azuma Nintendo Switch box','two-piece','gaming-entertainment',[('143444400','hero','Guardians of Azuma Nintendo Switch box.')]),
('doll-people-set','The Doll People Set box','two-piece','other',[('143530641','hero','The Doll People Set box.')]),
('gray-fleur-box','Gray box with fleur-de-lis design','two-piece','retail-gift',[('143642048','hero','Gray box with fleur-de-lis design.')]),
('omega-gray-box','Omega gray box','two-piece','retail-gift',[('143749749','hero','Omega gray box.')]),
]
log=[]
for slug,title,style,ind,ph in P:
    assert not os.path.exists(f'{R}1-ORIGINALS/{slug}') and not os.path.exists(f'_work/meta/{slug}.json'), slug
    os.makedirs(f'{R}1-ORIGINALS/{slug}')
    photos=[]
    for ts,role,alt in ph:
        src=glob.glob(f'{D}PXL_20261130_{ts}*.jpg'); assert len(src)==1,(ts,src); src=src[0]
        name=os.path.basename(src); before=h(src)
        dst=f'{R}1-ORIGINALS/{slug}/{name}'; shutil.copy2(src,dst); assert h(dst)==before,name
        os.rename(src,f'{R}_archive/_moved_{name}') if False else None
        e={'file':name,'role':role}
        if role: e['alt']=alt
        if role=='hero': e['wide']=True
        photos.append(e); log.append((before,f'1-ORIGINALS/{slug}/{name}'))
    json.dump({'slug':slug,'title':title,'box_style':style,'industry':ind,'finishes':[],'brand_ok':None,'notes':"Classified by Claude from the photos on 2026-11-30; not confirmed yet. Shot on the turntable.",'photos':photos},open(f'_work/meta/{slug}.json','w'),indent=1)
open('PHOTOS/_archive/intake_20261130b_hashes.txt','w').write('\n'.join(f'{a}  {b}' for a,b in log))
print(len(P),len(log))
