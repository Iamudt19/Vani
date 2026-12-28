"""One-time additive expansion for the CarePlus demo. Never modify reservations."""
import care

EXTRA = [('Sen','General Physician'),('Malik','Cardiologist'),('Sinha','Pediatrician'),
         ('Jha','Gynecologist'),('Mishra','Orthopedic'),('Mehta','Dermatologist'),
         ('Rao','Ophthalmologist'),('Bose','ENT Specialist'),('Nair','Dentist'),
         ('Joshi','Pulmonologist'),('Das','Gastroenterologist'),('Iyer','Endocrinologist'),
         ('Kapoor','Urologist'),('Patel','Nephrologist'),('Roy','Gynecologist'),
         ('Ahuja','General Physician'),('Ghosh','Dermatologist'),('Bhat','Neurologist'),
         ('Khan','Pediatrician'),('Prasad','Cardiologist')]


def expand(c):
    beds=c.select('beds',['id','type','room','daily']).fetchall()
    doctors=c.select('doctors',['id','name']).fetchall()
    rates=[r[3] for r in beds if r[1]=='General']
    ids={r[0] for r in beds}
    rooms={str(r[2]) for r in beds}
    n=11
    for _ in range(20-len(rates)):
        while f'B{n:02}' in ids or str(400+n) in rooms:
            n+=1
        c.insert('beds',dict(id=f'B{n:02}',type='General',room=str(400+n),daily=min(rates,default=1000),status='Vacant'))
        n+=1
    names={name.lower() for _,name in doctors}
    ids={key for key,_ in doctors}
    n=1
    for name,specialty in EXTRA[5:15]+EXTRA[:5]+EXTRA[15:]:
        if len(ids)>=20:break
        if name.lower() in names:continue
        while f'D{n:02}' in ids:n+=1
        key=f'D{n:02}'
        ids.add(key)
        start=8 if n%2 else 12
        c.insert('doctors',dict(id=key,name=name,specialty=specialty,weekdays='012345',
                                start=start,end=start+8,fee=500 if specialty=='General Physician' else 700))
    return dict(doctors=len(ids),generalBeds=max(20,len(rates)))


def deploy(db):
    marker={'_id':'careplus:capacity-20-v1'}
    if db['_vani_meta'].find_one(marker):return
    totals=care.transact(expand,timeout=45)
    db['_vani_meta'].update_one(marker,{'$setOnInsert':totals},upsert=True)
