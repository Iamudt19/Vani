"""Only editable display fields belong here. Scheduling uses booking.staff."""
import care

FIELDS = {
    'doctors': ('id', {'fee':int, 'specialty':str}),
    'nurses': ('id', {'department':str, 'shift':str, 'hours':str}),
    'services': ('name', {'rupees':int}),
    'departments': ('name', {'hours':str}),
    'beds': ('id', {'daily':int}),
    'ambulances': ('id', {'driver':str, 'rate':int}),
    'patients': ('id', {'name':str}),
    **{table: ('id', {'patient':str}) for table in ('appointments','labs','trips','bookings')}
}


def save(data):
    table,field,key=(data.get(k) for k in ('table','field','key'))
    if not all(isinstance(x,str) and x for x in (table,field,key)):
        raise ValueError('Choose a row and field.')
    primary,fields=FIELDS.get(table,(None,{}))
    kind=fields.get(field)
    old,value=data.get('previous'),data.get('value')
    if not kind or type(old) is not kind or type(value) is not kind:
        raise ValueError('This change is not supported.')
    if kind is int:
        if not 1<=value<=1000000:
            raise ValueError('Enter a whole rupee amount between 1 and 1,000,000.')
    else:
        value=value.strip()
        if not value or len(value)>100 or not value.isprintable():
            raise ValueError('Enter 1 to 100 printable characters.')
    if old==value:
        raise ValueError('The value has not changed.')

    def update(c):
        where={primary:key,field:old}
        if field=='patient':
            where['status']={'$in':['Confirmed','Reserved','Pending approval']}
        if not c.update(table,{field:value},where).rowcount:
            raise ValueError('Row changed or closed. Refresh and review before editing.')
    care.transact(update)
