"""
Backend HotelGuard (Flask + MongoDB).

Model dilatih di notebook (03_RandomForest dan 04_XGBoost) lalu disimpan ke MongoDB dalam format JSON.
Backend ini tidak melatih model; ia hanya membaca model JSON untuk prediksi.

Koleksi MongoDB:
  reservasi           data bersih bawaan (dari notebook 02)
  encoder             aturan One-Hot Encoding (dari notebook 02)
  model               model XGBoost dan Random Forest dalam format JSON (dari notebook 03 dan 04)
  evaluasi            hasil pengujian kedua model (dari notebook 05)
  pengguna            akun login (password disimpan dalam bentuk hash)
  dataset             daftar data unggahan pengguna dan data yang sedang aktif
  reservasi_unggahan  data bersih hasil unggahan pengguna
  unggahan            potongan file CSV yang sedang diunggah

Endpoint:
  POST /api/login                 masuk, mendapat token
  GET  /api/status                dataset yang sedang aktif
  POST /api/upload/mulai          mulai unggah file CSV
  POST /api/upload/bagian         kirim satu potongan file (maksimal sekitar 3 MB)
  POST /api/upload/inspect        gabungkan potongan, cek mentah/bersih, preview 10 data
  POST /api/preprocess            bersihkan data mentah (langkah sama dengan notebook 02)
  GET  /api/download/<id>         unduh data bersih per bagian
  POST /api/dataset/bawaan        kembali memakai data bawaan
  GET  /api/dashboard             angka dan grafik Dashboard
  GET  /api/evaluasi              hasil pengujian kedua model
  GET  /api/opsi                  pilihan isian form Prediksi
  POST /api/predict               prediksi satu reservasi beserta tiga alasan utama (SHAP)
"""
import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from flask import Flask, Response, jsonify, request


# ---------------------------------------------------------------------------
# Konfigurasi (.env dibaca manual saat dijalankan di laptop; di Vercel diisi di Environment Variables)
# ---------------------------------------------------------------------------
def baca_env():
    f = Path(__file__).resolve().parent.parent / '.env'
    if f.exists():
        for baris in f.read_text().splitlines():
            if '=' in baris and not baris.strip().startswith('#'):
                k, v = baris.split('=', 1)
                os.environ.setdefault(k.strip(), v.strip())


baca_env()
MONGODB_URI = os.environ.get('MONGODB_URI', 'mongodb://localhost:27017')
NAMA_DB = os.environ.get('MONGODB_DB', 'hotelguard')
SECRET_KEY = os.environ.get('SECRET_KEY', 'ganti-dengan-teks-acak')
AKUN_AWAL = (os.environ.get('ADMIN_USERNAME', 'ayu'), os.environ.get('ADMIN_PASSWORD', 'peib2026'),
             os.environ.get('ADMIN_NAMA', 'Ayu'))
SEED = 42
BARIS_PER_UNDUHAN = 20_000

app = Flask(__name__)
_db = None
_cache = {}


def db():
    global _db
    if _db is None:
        from pymongo import MongoClient
        _db = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=8000)[NAMA_DB]
    return _db


def sekarang():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def gagal(pesan, kode=400):
    return jsonify(error=pesan), kode


def jsonable(x):
    if isinstance(x, dict):
        return {k: jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, np.floating):
        return None if np.isnan(x) else float(x)
    if isinstance(x, np.bool_):
        return bool(x)
    if isinstance(x, float) and np.isnan(x):
        return None
    return x


@app.after_request
def cors(resp):
    resp.headers['Access-Control-Allow-Origin'] = '*'
    resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
    resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    return resp


@app.errorhandler(Exception)
def error(e):
    kode = getattr(e, 'code', 500)
    return jsonify(error=str(getattr(e, 'description', e))), kode if isinstance(kode, int) else 500


# ---------------------------------------------------------------------------
# Login: password disimpan sebagai hash PBKDF2, token ditandatangani HMAC (berlaku 7 hari)
# ---------------------------------------------------------------------------
def hash_password(password, garam=None):
    garam = garam or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac('sha256', password.encode(), garam.encode(), 100_000).hex()
    return f'{garam}${h}'


def cek_password(password, tersimpan):
    garam, _ = tersimpan.split('$', 1)
    return hmac.compare_digest(hash_password(password, garam), tersimpan)


def buat_token(username):
    isi = f'{username}|{int(time.time()) + 7 * 24 * 3600}'
    tanda = hmac.new(SECRET_KEY.encode(), isi.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f'{isi}|{tanda}'.encode()).decode()


def cek_token(token):
    try:
        username, batas, tanda = base64.urlsafe_b64decode(token.encode()).decode().split('|')
    except Exception:  # noqa: BLE001
        return None
    benar = hmac.new(SECRET_KEY.encode(), f'{username}|{batas}'.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(tanda, benar) or int(batas) < time.time():
        return None
    return username


def pastikan_akun_awal():
    # akun pertama dibuat otomatis jika koleksi pengguna masih kosong
    if db()['pengguna'].count_documents({}) == 0:
        u, p, nama = AKUN_AWAL
        db()['pengguna'].insert_one(dict(_id=u, nama=nama, password=hash_password(p), dibuat_pada=sekarang()))


@app.before_request
def wajib_login():
    if request.method == 'OPTIONS':
        return Response(status=204)
    if not request.path.startswith('/api/') or request.path == '/api/login':
        return None
    token = request.headers.get('Authorization', '').removeprefix('Bearer ').strip()
    if not cek_token(token):
        return gagal('Sesi berakhir, silakan masuk lagi.', 401)
    return None


@app.post('/api/login')
def login():
    body = request.get_json(silent=True) or {}
    username = str(body.get('username', '')).strip().lower()
    pastikan_akun_awal()
    akun = db()['pengguna'].find_one({'_id': username})
    if not akun or not cek_password(str(body.get('password', '')), akun['password']):
        return gagal('Username atau password salah.', 401)
    return jsonify(token=buat_token(username), nama=akun.get('nama', username))


# ---------------------------------------------------------------------------
# Preprocessing data mentah (langkah sama dengan notebook 02)
# ---------------------------------------------------------------------------
BULAN_EN = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
            'August', 'September', 'October', 'November', 'December']
RAW_REQUIRED = [
    'hotel', 'is_canceled', 'lead_time', 'arrival_date_year', 'arrival_date_month',
    'stays_in_weekend_nights', 'stays_in_week_nights', 'adults', 'children', 'babies',
    'meal', 'country', 'market_segment', 'distribution_channel', 'is_repeated_guest',
    'previous_cancellations', 'previous_bookings_not_canceled', 'reserved_room_type',
    'deposit_type', 'agent', 'company', 'days_in_waiting_list', 'customer_type', 'adr',
    'required_car_parking_spaces', 'total_of_special_requests',
]
LEAKAGE = ['reservation_status', 'reservation_status_date', 'assigned_room_type', 'booking_changes']
FITUR_NUMERIK = ['lead_time', 'adr', 'total_malam', 'total_tamu', 'previous_cancellations',
                 'previous_bookings_not_canceled', 'days_in_waiting_list',
                 'required_car_parking_spaces', 'total_of_special_requests']
FITUR_BINER = ['is_repeated_guest', 'punya_company']
FITUR_ORDINAL = ['arrival_date_month']
FITUR_NOMINAL = ['hotel', 'meal', 'country', 'market_segment', 'distribution_channel',
                 'reserved_room_type', 'deposit_type', 'customer_type', 'agent']
FITUR = FITUR_NUMERIK + FITUR_BINER + FITUR_ORDINAL + FITUR_NOMINAL
LABEL = 'is_canceled'
CLEAN_COLS = ['arrival_date_year'] + FITUR + [LABEL]


def is_clean(df):
    return set(CLEAN_COLS).issubset(df.columns) and not set(RAW_REQUIRED).issubset(df.columns)


def is_raw(df):
    return all(c in df.columns for c in RAW_REQUIRED)


def rb(n):
    return f'{n:,}'.replace(',', '.')


def clean_raw(df):
    d = df.copy()
    laporan = []
    n0, k0 = d.shape

    bocor = [c for c in LEAKAGE if c in d.columns]
    d = d.drop(columns=bocor)
    laporan.append(dict(judul='Hapus kolom kebocoran data', detail=', '.join(bocor) or 'tidak ada kolom kebocoran',
                        hasil=f'{len(bocor)} kolom'))

    n_missing = int(d[['company', 'agent', 'country', 'children']].isna().sum().sum())
    d['punya_company'] = d['company'].notna().astype(int)
    d = d.drop(columns=['company'])
    d['agent'] = d['agent'].fillna(0).astype(int)
    d['country'] = d['country'].fillna('Unknown')
    d['children'] = d['children'].fillna(0).astype(int)
    laporan.append(dict(judul='Isi missing value',
                        detail='company jadi flag punya_company, agent jadi 0, country jadi Unknown, children jadi 0',
                        hasil=f'{rb(n_missing)} sel'))

    tamu = d['adults'] + d['children'] + d['babies']
    buang = (tamu <= 0) | (d['adr'] < 0) | (d['adr'] > 1000)
    d = d[~buang]
    laporan.append(dict(judul='Hapus data tidak wajar', detail='Reservasi tanpa tamu dan ADR di luar 0 sampai 1.000',
                        hasil=f'{rb(int(buang.sum()))} baris'))

    d['meal'] = d['meal'].replace('Undefined', 'SC')
    undef = (d['market_segment'] == 'Undefined') | (d['distribution_channel'] == 'Undefined')
    d = d[~undef]
    laporan.append(dict(judul='Rapikan kategori', detail='meal Undefined jadi SC, segmen/channel Undefined dihapus',
                        hasil=f'{int(undef.sum())} baris'))

    vc = d['reserved_room_type'].value_counts()
    langka = list(vc[vc < 100].index)
    d['reserved_room_type'] = d['reserved_room_type'].where(~d['reserved_room_type'].isin(langka), 'Lainnya')
    laporan.append(dict(judul='Gabungkan tipe kamar langka', detail='Tipe kamar dengan kurang dari 100 data jadi Lainnya',
                        hasil=f'{len(langka)} kategori'))

    n_sebelum = len(d)
    d = d.drop_duplicates(keep='first')
    laporan.append(dict(judul='Hapus data duplikat', detail='Baris yang identik di semua kolom',
                        hasil=f'{rb(n_sebelum - len(d))} baris'))

    d['total_malam'] = d['stays_in_weekend_nights'] + d['stays_in_week_nights']
    d['total_tamu'] = d['adults'] + d['children'] + d['babies']
    d['arrival_date_month'] = d['arrival_date_month'].map({b: i for i, b in enumerate(BULAN_EN, 1)})
    d['agent'] = d['agent'].astype(str).replace({'0': 'Tanpa agen'})
    laporan.append(dict(judul='Feature engineering', detail='total_malam, total_tamu, bulan diubah jadi angka 1 sampai 12',
                        hasil='2 fitur baru'))

    d = d[CLEAN_COLS].reset_index(drop=True)
    n_kolom = len(encoder()['kolom'])
    laporan.append(dict(judul='Encoding', detail='One-Hot Encoding 9 fitur kategori (country dan agent: 15 teratas + Lainnya)',
                        hasil=f'{n_kolom} fitur'))
    info = dict(baris_awal=int(n0), kolom_awal=int(k0), baris_bersih=int(len(d)), kolom_bersih=int(d.shape[1]),
                kolom_model=n_kolom + 1, persen_batal=round(float(d[LABEL].mean() * 100), 2))
    return d, laporan, info


# ---------------------------------------------------------------------------
# Model JSON: encoding, penelusuran pohon, dan SHAP (model dilatih di notebook 03 dan 04)
# ---------------------------------------------------------------------------
NAMA_MODEL = {'xgboost': 'XGBoost', 'random_forest': 'Random Forest'}


def encoder():
    if 'encoder' not in _cache:
        _cache['encoder'] = db()['encoder'].find_one({'_id': 'terbaru'})
        if _cache['encoder'] is None:
            raise RuntimeError('Encoder belum ada di MongoDB. Jalankan notebook 02_Preprocessing.')
    return _cache['encoder']


def model(kode):
    kunci = f'model_{kode}'
    if kunci not in _cache:
        m = db()['model'].find_one({'_id': kode})
        if m is None:
            raise RuntimeError(f'Model {NAMA_MODEL[kode]} belum ada di MongoDB. Jalankan notebook 03 dan 04.')
        m['edges_np'] = [np.array(e) for e in m['edges']]
        m['pohon_np'] = [tuple(np.array(p[k]) for k in 'fblrv') for p in m['pohon']]
        m['latar_np'] = np.array(m['latar'], dtype=np.float32)
        m['grup_np'] = [(f, np.array(i)) for f, i in m['grup']]
        _cache[kunci] = m
    return _cache[kunci]


def transform(baris, m):
    """One-Hot Encoding satu atau beberapa baris dengan aturan dari data latih."""
    d = pd.DataFrame(baris)
    X = np.zeros((len(d), len(m['kolom'])), dtype=np.float32)
    j = 0
    for c in FITUR_NUMERIK + FITUR_BINER + FITUR_ORDINAL:
        X[:, j] = d[c].to_numpy(dtype=np.float32)
        j += 1
    for c in FITUR_NOMINAL:
        s = d[c].astype(str)
        if c in m['top']:
            s = s.where(s.isin(m['top'][c]), 'Lainnya')
        v = s.to_numpy()
        for k in m['kategori'][c]:
            X[:, j] = (v == k)
            j += 1
    return X


def telusuri(Xb, feat, binv, left, right, value):
    node = np.zeros(len(Xb), dtype=np.int64)
    rows = np.arange(len(Xb))
    while True:
        internal = left[node] >= 0
        if not internal.any():
            return value[node]
        r, n = rows[internal], node[internal]
        node[r] = np.where(Xb[r, feat[n]] <= binv[n], left[n], right[n])


def output_model(m, X):
    """Log-odds untuk XGBoost, probabilitas untuk Random Forest (sama dengan notebook)."""
    Xb = np.empty(X.shape, dtype=np.uint8)
    for j, e in enumerate(m['edges_np']):
        Xb[:, j] = np.searchsorted(e, X[:, j], side='right')
    skor = [telusuri(Xb, *p) for p in m['pohon_np']]
    if m['jenis'] == 'xgboost':
        return m['base_score'] + m['learning_rate'] * np.sum(skor, axis=0)
    return np.mean(skor, axis=0)


def probabilitas(m, X):
    out = output_model(m, X)
    return 1 / (1 + np.exp(-out)) if m['jenis'] == 'xgboost' else out


def shap_permutasi(output_fn, X_jelas, X_latar, groups, n_perm=10, seed=42):
    rng = np.random.default_rng(seed)
    n, F = X_jelas.shape
    G = len(groups)
    col_group = np.zeros(F, dtype=np.int64)
    for gi, (_, cols) in enumerate(groups):
        col_group[cols] = gi
    NM = n * n_perm
    X_rep = np.repeat(X_jelas, n_perm, axis=0)
    Z = X_latar[rng.integers(0, len(X_latar), NM)]
    order = np.argsort(rng.random((NM, G)), axis=1)
    rank = np.argsort(order, axis=1)
    masuk = rank[:, col_group][:, None, :] < np.arange(G + 1)[None, :, None]
    data = np.where(masuk, X_rep[:, None, :], Z[:, None, :]).reshape(-1, F)
    out = output_fn(data).reshape(NM, G + 1)
    phi = np.zeros((NM, G))
    phi[np.arange(NM)[:, None], order] = out[:, 1:] - out[:, :-1]
    return phi.reshape(n, n_perm, G).mean(axis=1)


# ---------------------------------------------------------------------------
# Dataset aktif (bawaan dari notebook 02 atau hasil unggahan)
# ---------------------------------------------------------------------------
KOLOM_INFO = ['id', 'nama_file', 'sudah_bersih', 'baris_awal', 'kolom_awal', 'baris_bersih',
              'kolom_bersih', 'persen_batal', 'dibuat_pada']


def info_dataset(ds):
    return {k: ds.get(k) for k in KOLOM_INFO}


def dataset_bawaan():
    k = db()['reservasi']
    n = k.estimated_document_count()
    if n == 0:
        raise RuntimeError('Data bawaan belum ada di MongoDB. Jalankan notebook 02_Preprocessing.')
    batal = k.count_documents({LABEL: 1})
    return dict(id=None, nama_file='data_bawaan.csv', sudah_bersih=False, baris_awal=119390, kolom_awal=32,
                baris_bersih=n, kolom_bersih=len(CLEAN_COLS), persen_batal=round(batal / n * 100, 2))


def dataset_aktif():
    ds = db()['dataset'].find_one({'aktif': True})
    return ds if ds else dataset_bawaan()


def data_bersih(ds):
    if ds.get('id') is None:
        rows = db()['reservasi'].find({}, {'_id': 0, 'no': 0, 'bagian': 0, 'urutan': 0})
    else:
        rows = db()['reservasi_unggahan'].find({'dataset_id': ds['id']}, {'_id': 0, 'dataset_id': 0})
    return pd.DataFrame(list(rows))[CLEAN_COLS]


def simpan_data_bersih(ds_id, d):
    # Atlas gratis dibatasi 512 MB: hanya data unggahan terakhir yang disimpan, unggahan lama dihapus
    k = db()['reservasi_unggahan']
    k.delete_many({})
    db()['dataset'].delete_many({'_id': {'$ne': ds_id}})
    db()['dashboard'].delete_many({'_id': {'$nin': ['bawaan', ds_id]}})
    dok = d.assign(dataset_id=ds_id).to_dict('records')
    for i in range(0, len(dok), 10_000):
        k.insert_many(dok[i:i + 10_000])
    k.create_index('dataset_id')


def aktifkan(ds_id):
    db()['dataset'].update_many({'aktif': True}, {'$set': {'aktif': False}})
    if ds_id is not None:
        db()['dataset'].update_one({'_id': ds_id}, {'$set': {'aktif': True}})


@app.get('/api/status')
def status():
    return jsonify(dataset=info_dataset(dataset_aktif()))


@app.post('/api/dataset/bawaan')
def pakai_bawaan():
    aktifkan(None)
    return jsonify(dataset=info_dataset(dataset_aktif()))


# ---------------------------------------------------------------------------
# Unggah data: file dikirim per potongan karena batas ukuran request Vercel sekitar 4,5 MB
# ---------------------------------------------------------------------------
@app.post('/api/upload/mulai')
def upload_mulai():
    nama = str((request.get_json(silent=True) or {}).get('nama_file', 'data.csv'))
    if not nama.lower().endswith('.csv'):
        return gagal('File harus berformat CSV.')
    uid = secrets.token_hex(8)
    # potongan file dari unggahan yang tidak selesai (lebih dari 1 jam) dibuang
    satu_jam_lalu = datetime.fromtimestamp(time.time() - 3600, timezone.utc).isoformat(timespec='seconds')
    db()['unggahan'].delete_many({'dibuat': {'$lt': satu_jam_lalu}})
    return jsonify(id=uid)


@app.post('/api/upload/bagian')
def upload_bagian():
    body = request.get_json(force=True)
    uid, ke, isi = str(body.get('id', '')), int(body.get('ke', -1)), body.get('isi')
    if not re.fullmatch(r'[0-9a-f]{16}', uid) or ke < 0 or not isinstance(isi, str):
        return gagal('Potongan file tidak valid.')
    db()['unggahan'].replace_one({'_id': f'{uid}-{ke}'}, dict(_id=f'{uid}-{ke}', unggahan=uid, ke=ke, isi=isi,
                                                               dibuat=sekarang()), upsert=True)
    return jsonify(ok=True)


def baca_unggahan(uid):
    bagian = db()['unggahan'].find({'unggahan': uid}).sort('ke', 1)
    teks = ''.join(b['isi'] for b in bagian)
    if not teks:
        raise ValueError('File unggahan tidak ditemukan, silakan unggah ulang.')
    return pd.read_csv(io.StringIO(teks))


@app.post('/api/upload/inspect')
def upload_inspect():
    body = request.get_json(force=True)
    uid, nama = str(body.get('id', '')), str(body.get('nama_file', 'data.csv'))
    try:
        df = baca_unggahan(uid)
    except Exception as e:  # noqa: BLE001
        return gagal(f'File tidak bisa dibaca sebagai CSV: {e}')

    if is_raw(df):
        jenis = 'mentah'
        ds = dict(_id=uid, id=uid, nama_file=nama, sudah_bersih=False, baris_awal=len(df), kolom_awal=df.shape[1],
                  aktif=False, dibuat_pada=sekarang())
        ringkasan = dict(missing={c: int(df[c].isna().sum()) for c in ['company', 'agent', 'country', 'children']},
                         duplikat=int(df.duplicated().sum()))
        kolom_preview = ['hotel', 'is_canceled', 'lead_time', 'arrival_date_month', 'stays_in_weekend_nights',
                         'stays_in_week_nights', 'adults', 'children', 'meal', 'country', 'market_segment',
                         'deposit_type', 'agent', 'company', 'adr'] + (['reservation_status'] if 'reservation_status' in df else [])
    elif is_clean(df):
        jenis = 'bersih'
        df = df[CLEAN_COLS].copy()
        df['agent'] = df['agent'].astype(str)
        ds = dict(_id=uid, id=uid, nama_file=nama, sudah_bersih=True, baris_awal=len(df), kolom_awal=df.shape[1],
                  baris_bersih=len(df), kolom_bersih=df.shape[1], persen_batal=round(float(df[LABEL].mean() * 100), 2),
                  laporan=[], aktif=False, dibuat_pada=sekarang())
        simpan_data_bersih(uid, df)
        db()['unggahan'].delete_many({'unggahan': uid})
        ringkasan = dict(missing=int(df.isna().sum().sum()), duplikat=0)
        kolom_preview = list(df.columns)
    else:
        kurang = [c for c in RAW_REQUIRED if c not in df.columns]
        return gagal('Format kolom tidak dikenali. Kolom yang belum ada: ' + ', '.join(kurang[:10]))

    db()['dataset'].replace_one({'_id': uid}, ds, upsert=True)
    if jenis == 'bersih':
        aktifkan(uid)
    prev = df[kolom_preview].head(10).astype(object).where(df[kolom_preview].head(10).notna(), None)
    return jsonify(jsonable(dict(jenis=jenis, dataset=info_dataset(ds), baris=len(df), kolom=df.shape[1],
                                 preview_kolom=kolom_preview, preview=prev.values.tolist(), ringkasan=ringkasan)))


@app.post('/api/preprocess')
def preprocess():
    ds_id = str(request.get_json(force=True).get('dataset_id', ''))
    ds = db()['dataset'].find_one({'_id': ds_id})
    if not ds:
        return gagal('Dataset tidak ditemukan.', 404)
    d, laporan, info = clean_raw(baca_unggahan(ds_id))
    simpan_data_bersih(ds_id, d)
    db()['unggahan'].delete_many({'unggahan': ds_id})
    db()['dataset'].update_one({'_id': ds_id}, {'$set': dict(
        baris_bersih=info['baris_bersih'], kolom_bersih=info['kolom_bersih'],
        persen_batal=info['persen_batal'], laporan=laporan)})
    aktifkan(ds_id)
    return jsonify(jsonable(dict(laporan=laporan, info=info, dataset=info_dataset(db()['dataset'].find_one({'_id': ds_id})))))


@app.get('/api/download/<ds_id>')
def download(ds_id):
    """Data bersih dikirim per bagian (20.000 baris) agar tidak melebihi batas ukuran respons Vercel."""
    ds = db()['dataset'].find_one({'_id': ds_id})
    if not ds or ds.get('baris_bersih') is None:
        return gagal('Data bersih belum tersedia.', 404)
    bagian = int(request.args.get('bagian', 0))
    rows = db()['reservasi_unggahan'].find({'dataset_id': ds_id}, {'_id': 0, 'dataset_id': 0}) \
        .sort('_id', 1).skip(bagian * BARIS_PER_UNDUHAN).limit(BARIS_PER_UNDUHAN)
    d = pd.DataFrame(list(rows), columns=CLEAN_COLS)
    total = -(-ds['baris_bersih'] // BARIS_PER_UNDUHAN)
    nama = re.sub(r'\.csv$', '', ds['nama_file']) + '_bersih.csv'
    return jsonify(nama=nama, bagian=bagian, total_bagian=total, csv=d.to_csv(index=False, header=(bagian == 0)))


# ---------------------------------------------------------------------------
# Dashboard (dihitung sekali per dataset lalu disimpan di koleksi dataset)
# ---------------------------------------------------------------------------
BLN_PANJANG = ['Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni', 'Juli', 'Agustus', 'September',
               'Oktober', 'November', 'Desember']
BLN = ['Jan', 'Feb', 'Mar', 'Apr', 'Mei', 'Jun', 'Jul', 'Agu', 'Sep', 'Okt', 'Nov', 'Des']
NEGARA = {'PRT': 'Portugal', 'GBR': 'Inggris', 'FRA': 'Prancis', 'ESP': 'Spanyol', 'DEU': 'Jerman',
          'ITA': 'Italia', 'IRL': 'Irlandia', 'BEL': 'Belgia', 'BRA': 'Brasil', 'NLD': 'Belanda',
          'USA': 'Amerika Serikat', 'CHE': 'Swiss', 'CN': 'Kanada', 'AUT': 'Austria', 'CHN': 'Tiongkok',
          'SWE': 'Swedia', 'POL': 'Polandia', 'ISR': 'Israel', 'RUS': 'Rusia', 'NOR': 'Norwegia'}


def koma(x, d=1):
    return f'{x:.{d}f}'.replace('.', ',')


def r(x, d=2):
    return round(float(x), d)


def hitung_dashboard(d):
    d = d.copy()
    d['pendapatan'] = d['adr'] * d['total_malam']
    batal = d[LABEL] == 1
    total, n_batal = len(d), int(batal.sum())
    hilang, real = float(d.loc[batal, 'pendapatan'].sum()), float(d.loc[~batal, 'pendapatan'].sum())

    per_hotel = d.groupby('hotel')[LABEL].agg(['size', 'sum', 'mean'])
    kpi = dict(total=total, batal=n_batal, persen_batal=r(n_batal / total * 100, 1), adr=r(d['adr'].mean()),
               hilang=r(hilang), realisasi=r(real), persen_hilang=r(hilang / (hilang + real) * 100, 1) if hilang + real else 0,
               lead=r(d['lead_time'].mean(), 1),
               hotel=[dict(nama=h, jumlah=int(v['size']), persen=r(v['size'] / total * 100, 0), batal=int(v['sum']),
                           persen_batal=r(v['mean'] * 100, 1)) for h, v in per_hotel.iterrows()])

    d['periode'] = d['arrival_date_year'].astype(int) * 100 + d['arrival_date_month'].astype(int)
    per = d.groupby('periode').agg(total=(LABEL, 'size'), batal=(LABEL, 'sum'))
    rev = d.groupby(['periode', LABEL])['pendapatan'].sum().unstack(fill_value=0)
    label = [f"{BLN[p % 100 - 1]} {str(p // 100)[2:]}" for p in per.index]
    tren = dict(label=label, total=per['total'].astype(int).tolist(), batal=per['batal'].astype(int).tolist(),
                realisasi=[r(v / 1000, 1) for v in rev.get(0, pd.Series(0, index=per.index)).reindex(per.index, fill_value=0)],
                hilang=[r(v / 1000, 1) for v in rev.get(1, pd.Series(0, index=per.index)).reindex(per.index, fill_value=0)])

    ch = d.groupby('distribution_channel')[LABEL].agg(['size', 'mean']).sort_values('size', ascending=False)
    channel = [dict(nama=k, porsi=r(v['size'] / total * 100, 1), persen_batal=r(v['mean'] * 100, 1)) for k, v in ch.iterrows()]

    hm = d.pivot_table(index='hotel', columns='arrival_date_month', values=LABEL, aggfunc='mean')
    heatmap = dict(bulan=BLN, baris=[dict(hotel=h, nilai=[None if pd.isna(hm.loc[h].get(m)) else r(hm.loc[h].get(m) * 100, 0)
                                                           for m in range(1, 13)]) for h in hm.index])

    ng = d.groupby('country')[LABEL].agg(['size', 'mean']).sort_values('size', ascending=False).head(5)
    negara = [dict(kode=k, nama=NEGARA.get(k, k), jumlah=int(v['size']), persen_batal=r(v['mean'] * 100, 1)) for k, v in ng.iterrows()]

    sg = d.groupby('market_segment')[LABEL].agg(['size', 'mean'])
    sg = sg[sg['size'] >= 100].sort_values('mean', ascending=False).head(5)
    segmen = [dict(nama=k, jumlah=int(v['size']), persen_batal=r(v['mean'] * 100, 1)) for k, v in sg.iterrows()]

    kel = pd.cut(d['lead_time'], [-1, 7, 30, 90, 180, np.inf], labels=['0-7', '8-30', '31-90', '91-180', '>180'])
    lt = d.groupby(kel, observed=False)[LABEL].agg(['size', 'mean'])
    lead = [dict(kelompok=str(k), jumlah=int(v['size']), persen_batal=r(v['mean'] * 100, 1) if v['size'] else 0)
            for k, v in lt.iterrows()]

    insight = []
    if lead[0]['persen_batal'] > 0:
        insight.append(f"Pemesanan lebih dari 180 hari sebelumnya batal {koma(lead[-1]['persen_batal'] / lead[0]['persen_batal'], 1)} "
                       f"kali lebih sering dibanding 0-7 hari.")
    if heatmap['baris']:
        b0 = max(heatmap['baris'], key=lambda x: max(v or 0 for v in x['nilai']))
        i_max = int(np.nanargmax([v if v is not None else np.nan for v in b0['nilai']]))
        insight.append(f"Tingkat pembatalan tertinggi terjadi di {b0['hotel']} pada bulan {BLN_PANJANG[i_max]} ({b0['nilai'][i_max]:.0f}%).")
    if segmen:
        s0 = segmen[0]
        insight.append(f"Segmen {s0['nama']} menyumbang {koma(s0['jumlah'] / total * 100, 0)}% reservasi dengan tingkat batal "
                       f"{koma(s0['persen_batal'], 1)}%, tertinggi di antara segmen.")
    return jsonable(dict(kpi=kpi, tren=tren, channel=channel, heatmap=heatmap, negara=negara,
                         segmen=segmen, lead=lead, insight=insight))


def evaluasi_model():
    if 'evaluasi' not in _cache:
        ev = db()['evaluasi'].find_one({'_id': 'terbaru'}, {'_id': 0})
        if ev is None:
            raise RuntimeError('Hasil evaluasi belum ada di MongoDB. Jalankan notebook 05_Evaluasi_SHAP.')
        _cache['evaluasi'] = ev
    return _cache['evaluasi']


@app.get('/api/dashboard')
def dashboard():
    ds = dataset_aktif()
    kunci = ds['id'] or 'bawaan'
    simpanan = db()['dashboard'].find_one({'_id': kunci})
    if not simpanan or simpanan.get('baris') != ds['baris_bersih']:
        simpanan = dict(_id=kunci, baris=ds['baris_bersih'], isi=hitung_dashboard(data_bersih(ds)))
        db()['dashboard'].replace_one({'_id': kunci}, simpanan, upsert=True)
    ev = evaluasi_model()
    model_ = [dict(kode=k, nama=v['nama'], accuracy=v['accuracy'], precision=v['precision'], recall=v['recall'],
                   f1=v['f1'], terbaik=(k == ev['terbaik'])) for k, v in ev['model'].items()]
    return jsonify(dict(dataset=info_dataset(ds), **simpanan['isi'], model=model_, data_uji=ev['data']['uji']))


@app.get('/api/evaluasi')
def evaluasi():
    return jsonify(evaluasi_model())


# ---------------------------------------------------------------------------
# Prediksi satu reservasi
# ---------------------------------------------------------------------------
INPUT = ['hotel', 'arrival_date_month', 'lead_time', 'total_malam', 'total_tamu', 'adr',
         'market_segment', 'deposit_type', 'total_of_special_requests', 'required_car_parking_spaces', 'country']
ANGKA = {'arrival_date_month', 'lead_time', 'total_malam', 'total_tamu', 'adr',
         'total_of_special_requests', 'required_car_parking_spaces'}
PILIHAN = {
    'hotel': ['City Hotel', 'Resort Hotel'],
    'market_segment': ['Online TA', 'Offline TA/TO', 'Direct', 'Groups', 'Corporate', 'Complementary', 'Aviation'],
    'deposit_type': ['No Deposit', 'Non Refund', 'Refundable'],
}
BATAS = {'arrival_date_month': (1, 12), 'total_tamu': (1, None), 'adr': (0, 1000)}


def nama_negara(kode):
    return 'Negara lain' if kode == 'Lainnya' else NEGARA.get(kode, kode)


def kalimat(fitur, v):
    teks = {
        'lead_time': lambda: f'Lead time {v:g} hari',
        'required_car_parking_spaces': lambda: 'Tidak meminta tempat parkir' if v == 0 else f'Meminta {v:g} tempat parkir',
        'total_of_special_requests': lambda: 'Tidak ada special request' if v == 0 else f'Ada {v:g} special request',
        'arrival_date_month': lambda: f'Kedatangan bulan {BLN_PANJANG[int(v) - 1]}',
        'adr': lambda: f'Harga kamar €{v:g} per malam',
        'total_malam': lambda: f'Menginap {v:g} malam',
        'total_tamu': lambda: f'{v:g} tamu',
        'market_segment': lambda: f'Segmen {v}',
        'deposit_type': lambda: f'Deposit {v}',
        'country': lambda: f'Tamu dari {nama_negara(v)}',
    }
    return teks.get(fitur, lambda: str(v))()


@app.post('/api/predict')
def predict():
    body = request.get_json(force=True)
    kode = body.get('model', 'xgboost')
    if kode not in NAMA_MODEL:
        return gagal('Model tidak dikenal.')
    m = model(kode)

    # isian lain memakai nilai paling umum di data latih; channel, agen, dan tipe pelanggan
    # memakai nilai paling umum untuk segmen pasar yang dipilih agar kombinasinya masuk akal
    baris = dict(m['bawaan'])
    for f in INPUT:
        if f not in body.get('data', {}):
            return gagal(f'Isian {f} belum diisi.')
        v = body['data'][f]
        try:
            baris[f] = float(v) if f in ANGKA else str(v)
        except (TypeError, ValueError):
            return gagal(f'Isian {f} harus berupa angka.')
        if f in ANGKA and (not np.isfinite(baris[f]) or baris[f] < 0):
            return gagal(f'Isian {f} harus berupa angka dan tidak boleh negatif.')
        if f in BATAS:
            lo, hi = BATAS[f]
            if baris[f] < lo or (hi is not None and baris[f] > hi):
                return gagal(f'Isian {f} harus di antara {lo} dan {hi}.' if hi is not None else f'Isian {f} minimal {lo}.')
        if f == 'arrival_date_month' and baris[f] != int(baris[f]):
            return gagal('Isian arrival_date_month harus bilangan bulat 1 sampai 12.')
        if f in PILIHAN and baris[f] not in PILIHAN[f]:
            return gagal(f'Isian {f} harus salah satu dari: ' + ', '.join(PILIHAN[f]) + '.')
        if f == 'country' and baris[f] not in m['top']['country'] + ['Lainnya']:
            return gagal('Isian country harus salah satu negara pada daftar atau Lainnya.')
    baris.update(m.get('bawaan_segmen', {}).get(baris['market_segment'], {}))
    X = transform([baris], m)
    prob = float(probabilitas(m, X)[0])

    # SHAP hanya untuk isian pengguna: fitur lain dibuat sama dengan baris yang diprediksi
    grup = [g for g in m['grup_np'] if g[0] in INPUT]
    lain = np.concatenate([g[1] for g in m['grup_np'] if g[0] not in INPUT])
    latar = m['latar_np'].copy()
    latar[:, lain] = X[0, lain]
    phi = shap_permutasi(lambda Z: output_model(m, Z), X, latar, grup, n_perm=30, seed=SEED)[0]
    alasan = [dict(fitur=grup[i][0], teks=kalimat(grup[i][0], baris[grup[i][0]]),
                   arah='menaikkan risiko' if phi[i] > 0 else 'menurunkan risiko', nilai=round(float(phi[i]), 4))
              for i in np.argsort(-np.abs(phi))[:3]]
    risiko = 'rendah' if prob < 0.35 else 'sedang' if prob < 0.7 else 'tinggi'
    return jsonify(jsonable(dict(model=NAMA_MODEL[kode], probabilitas=round(prob * 100, 1), batal=prob >= 0.5,
                                 risiko=risiko, alasan=alasan)))


@app.get('/api/opsi')
def opsi():
    top = encoder()['top']['country']
    negara = [dict(kode=k, nama=nama_negara(k)) for k in top] + [dict(kode='Lainnya', nama='Negara lain')]
    return jsonify(negara=negara, segmen=PILIHAN['market_segment'], deposit=PILIHAN['deposit_type'])


@app.get('/')
def root():
    return jsonify(app='HotelGuard API')


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 5000)), debug=True)
