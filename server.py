import csv
import io
import sqlite3
import time
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ayarlar import ORTA, KOTU, ARALIK_SN

BASE = Path(__file__).parent
DB = str(BASE / 'havakarnesi.db')
STATIC = BASE / 'static'
STATIC.mkdir(exist_ok=True)

# Seviye hesabi: 0 iyi, 1 orta, 2 kotu (esikler ayarlar.py'den gelir)
SEVIYE = 'CASE WHEN ratio >= %s THEN 2 WHEN ratio >= %s THEN 1 ELSE 0 END' % (KOTU, ORTA)

app = FastAPI(title='HavaKarnesi')
app.mount('/static', StaticFiles(directory=str(STATIC)), name='static')


def baglan():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def kur():
    con = baglan()
    con.execute('''CREATE TABLE IF NOT EXISTS olcum(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL, device TEXT, room TEXT, seq INTEGER,
        temp REAL, hum REAL, mq_raw REAL, ratio REAL,
        slope REAL, pred REAL, fan INTEGER, level INTEGER,
        rssi INTEGER, warm INTEGER)''')
    con.execute('CREATE INDEX IF NOT EXISTS ix_ts ON olcum(ts)')
    con.execute('CREATE INDEX IF NOT EXISTS ix_room_ts ON olcum(room, ts)')
    con.commit()
    con.close()


kur()


class Olcum(BaseModel):
    device: str
    room: str
    seq: int
    temp: float
    hum: float
    mq_raw: float
    ratio: float
    slope: float
    pred: float
    fan: int
    level: int
    rssi: int
    warm: int = 1


def harf(yuzde):
    if yuzde < 5:
        return 'A'
    if yuzde < 15:
        return 'B'
    if yuzde < 30:
        return 'C'
    return 'D'


def filtre(room, since, until, warm_only=True):
    kos = []
    arg = []
    if room and room != 'all':
        odalar = [r for r in room.split(',') if r]
        if odalar:
            kos.append('room IN (' + ','.join('?' * len(odalar)) + ')')
            arg += odalar
    if since:
        kos.append('ts >= ?')
        arg.append(since)
    if until:
        kos.append('ts <= ?')
        arg.append(until)
    if warm_only:
        kos.append('warm = 1')
    sql = (' WHERE ' + ' AND '.join(kos)) if kos else ''
    return sql, arg


@app.post('/api/data')
def veri_al(o: Olcum):
    con = baglan()
    con.execute(
        'INSERT INTO olcum(ts,device,room,seq,temp,hum,mq_raw,ratio,slope,pred,fan,level,rssi,warm) '
        'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (time.time(), o.device, o.room, o.seq, o.temp, o.hum, o.mq_raw, o.ratio,
         o.slope, o.pred, o.fan, o.level, o.rssi, o.warm))
    con.commit()
    con.close()
    return {'ok': True}


@app.get('/')
def anasayfa():
    return FileResponse(STATIC / 'index.html')


@app.get('/api/config')
def ayar():
    return {'orta': ORTA, 'kotu': KOTU, 'aralik_sn': ARALIK_SN}


@app.get('/api/latest')
def son():
    con = baglan()
    satir = con.execute('SELECT * FROM olcum ORDER BY id DESC LIMIT 1').fetchone()
    con.close()
    return dict(satir) if satir else {}


@app.get('/api/rooms')
def odalar():
    con = baglan()
    satirlar = con.execute('''SELECT room, COUNT(*) AS n, MIN(ts) AS ilk, MAX(ts) AS son_ts
                              FROM olcum GROUP BY room ORDER BY room''').fetchall()
    sonuc = []
    for s in satirlar:
        son_satir = con.execute('SELECT * FROM olcum WHERE room = ? ORDER BY ts DESC LIMIT 1',
                                (s['room'],)).fetchone()
        sonuc.append({'room': s['room'], 'n': s['n'], 'ilk': s['ilk'],
                      'son_ts': s['son_ts'], 'son': dict(son_satir)})
    con.close()
    return sonuc


@app.get('/api/series')
def seri(room: str = 'all', since: float = 0, until: float = 0, bucket: int = 60):
    kos, arg = filtre(room, since, until)
    sql = ('''SELECT room, CAST(ts / ? AS INTEGER) * ? AS t,
              AVG(ratio) AS ratio, AVG(pred) AS pred,
              AVG(CASE WHEN temp > -100 THEN temp END) AS temp,
              AVG(CASE WHEN hum > -100 THEN hum END) AS hum,
              MAX(fan) AS fan, COUNT(*) AS n
              FROM olcum''' + kos + ' GROUP BY room, t ORDER BY t')
    con = baglan()
    satirlar = con.execute(sql, [bucket, bucket] + arg).fetchall()
    con.close()
    return [dict(s) for s in satirlar]


@app.get('/api/heatmap')
def isi(room: str = 'all', since: float = 0, until: float = 0):
    kos, arg = filtre(room, since, until)
    sql = ('''SELECT room, strftime('%Y-%m-%d', ts, 'unixepoch', 'localtime') AS gun,
              CAST(strftime('%H', ts, 'unixepoch', 'localtime') AS INTEGER) AS saat,
              AVG(ratio) AS ratio, COUNT(*) AS n
              FROM olcum''' + kos + ' GROUP BY room, gun, saat ORDER BY gun, room, saat')
    con = baglan()
    satirlar = con.execute(sql, arg).fetchall()
    con.close()
    return [dict(s) for s in satirlar]


@app.get('/api/summary')
def ozet(room: str = 'all', since: float = 0, until: float = 0):
    kos, arg = filtre(room, since, until)
    sql = ('SELECT room, COUNT(*) AS n, AVG(ratio) AS ort, MAX(ratio) AS maks, '
           'AVG(CASE WHEN (' + SEVIYE + ') >= 1 THEN 1.0 ELSE 0.0 END) * 100 AS kotu_yuzde, '
           'AVG(CASE WHEN (' + SEVIYE + ') = 2 THEN 1.0 ELSE 0.0 END) * 100 AS cok_kotu_yuzde, '
           'SUM(fan) AS fan_n, '
           'AVG(CASE WHEN temp > -100 THEN temp END) AS temp, '
           'AVG(CASE WHEN hum > -100 THEN hum END) AS hum '
           'FROM olcum' + kos + ' GROUP BY room ORDER BY room')
    con = baglan()
    satirlar = con.execute(sql, arg).fetchall()
    con.close()
    sonuc = []
    for s in satirlar:
        d = dict(s)
        d['olcum_dk'] = d['n'] * ARALIK_SN / 60.0
        d['fan_dk'] = (d['fan_n'] or 0) * ARALIK_SN / 60.0
        d['tasarruf'] = 100.0 - d['fan_dk'] / d['olcum_dk'] * 100.0 if d['olcum_dk'] > 0 else 0
        d['not'] = harf(d['kotu_yuzde'] or 0)
        sonuc.append(d)
    return sonuc


@app.get('/api/records')
def kayitlar(room: str = 'all', since: float = 0, until: float = 0,
             limit: int = 50, offset: int = 0, warm: int = 1):
    kos, arg = filtre(room, since, until, bool(warm))
    con = baglan()
    toplam = con.execute('SELECT COUNT(*) FROM olcum' + kos, arg).fetchone()[0]
    satirlar = con.execute(
        'SELECT *, (' + SEVIYE + ') AS sev FROM olcum' + kos + ' ORDER BY ts DESC LIMIT ? OFFSET ?',
        arg + [limit, offset]).fetchall()
    con.close()
    return {'toplam': toplam, 'satirlar': [dict(s) for s in satirlar]}


@app.get('/api/export.csv')
def disari(room: str = 'all', since: float = 0, until: float = 0, warm: int = 0):
    kos, arg = filtre(room, since, until, bool(warm))
    con = baglan()
    satirlar = con.execute('SELECT * FROM olcum' + kos + ' ORDER BY ts', arg).fetchall()
    con.close()
    buf = io.StringIO()
    yaz = csv.writer(buf)
    yaz.writerow(['zaman', 'oda', 'sicaklik', 'nem', 'mq_ham', 'oran', 'tahmin', 'egim',
                  'fan', 'cihaz_seviye', 'rssi', 'isinma_bitti'])
    for s in satirlar:
        z = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(s['ts']))
        yaz.writerow([z, s['room'], s['temp'], s['hum'], s['mq_raw'], s['ratio'],
                      s['pred'], s['slope'], s['fan'], s['level'], s['rssi'], s['warm']])
    icerik = chr(0xFEFF) + buf.getvalue()
    return Response(content=icerik, media_type='text/csv',
                    headers={'Content-Disposition': 'attachment; filename=havakarnesi.csv'})