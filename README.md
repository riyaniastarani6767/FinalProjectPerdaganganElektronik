# HotelGuard

Aplikasi Business Intelligence untuk memprediksi pembatalan reservasi hotel memakai **Random Forest** dan **XGBoost** yang ditulis manual (tanpa scikit-learn), dilengkapi **SHAP** untuk menjelaskan alasan prediksi.

Kelompok 3 · Perdagangan Elektronik dan Intelligent Bisnis · Informatika Universitas Udayana

## Struktur folder

```
notebook/                    seluruh proses data dan model (CRISP-DM)
  00_Fungsi_Bersama.ipynb    fungsi yang dipakai beberapa notebook
  01_EDA.ipynb               memahami data dan pola pembatalan
  02_Preprocessing.ipynb     pembersihan data, split 80:20, encoding  -> MongoDB: reservasi, encoder
  03_RandomForest.ipynb      Random Forest manual, tuning, pruning     -> MongoDB: model
  04_XGBoost.ipynb           XGBoost manual, tuning, pruning           -> MongoDB: model
  05_Evaluasi_SHAP.ipynb     perbandingan model, baseline, SHAP        -> MongoDB: evaluasi
  data/hotel_bookings.csv    data mentah
backend/                     API Flask (satu file), membaca model JSON dari MongoDB
  api/index.py
frontend/                    tampilan Vue 3 + Tailwind CSS
```

| Menu | Fungsi |
|---|---|
| Dashboard | KPI, tren pembatalan, pendapatan hilang, channel, negara, segmen |
| Unggah Data | Unggah CSV, preview, preprocessing, unduh data bersih |
| Prediksi | Isi data satu reservasi, pilih model, hasil prediksi, alasan (SHAP), dan pengujian model |

Teknologi: Vue 3 + Tailwind CSS · Flask · numpy + pandas · MongoDB Atlas · Vercel

## Menjalankan

**1. Siapkan MongoDB.** Buat cluster gratis di MongoDB Atlas, lalu salin `backend/.env.example` menjadi `backend/.env` dan isi `MONGODB_URI`.

**2. Jalankan notebook berurutan** (02, 03, 04, 05; notebook 01 boleh kapan saja). Notebook membaca alamat database dari `backend/.env` dan menyimpan data, encoder, model, dan hasil evaluasi ke MongoDB.

```bash
conda create -n hotelguard python=3.11 -y
conda activate hotelguard
pip install -r backend/requirements.txt jupyter matplotlib
cd notebook
jupyter notebook
```

**3. Jalankan backend dan frontend.**

```bash
# Terminal 1
cd backend
python api/index.py          # http://localhost:5000

# Terminal 2
cd frontend
npm install
npm run dev                  # http://localhost:5173
```

Login awal: username dan password sesuai `ADMIN_USERNAME` dan `ADMIN_PASSWORD` di `backend/.env`.

## Deploy ke Vercel

| Proyek Vercel | Root Directory | Environment Variables |
|---|---|---|
| Backend | `backend` | `MONGODB_URI`, `MONGODB_DB`, `SECRET_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, `ADMIN_NAMA` |
| Frontend | `frontend` (framework Vite) | `VITE_API_URL` = alamat backend |

Di MongoDB Atlas, menu Network Access, tambahkan `0.0.0.0/0` agar Vercel bisa terhubung.

## Hasil model (data uji 20%)

| Model | Accuracy | Precision | Recall | F1-score |
|---|---|---|---|---|
| Random Forest | 79,61% | 59,23% | 84,50% | 69,64% |
| **XGBoost** | **82,21%** | **64,34%** | **80,17%** | **71,39%** |

Parameter dipilih dengan data validasi. Pruning yang terpilih: `gamma` = 1 pada XGBoost dan `ccp_alpha` = 0,00005 pada Random Forest. Selisih F1 data latih dan data uji 4,55 poin (XGBoost) dan 2,86 poin (Random Forest), sehingga model tidak overfitting.

Angka di atas adalah hasil menjalankan notebook di laptop kelompok (Mac). Di komputer lain angkanya bisa berbeda sedikit (sekitar 0,1 sampai 0,4 poin) karena pembulatan angka desimal berbeda antarprosesor. Aplikasi selalu menampilkan hasil yang tersimpan di MongoDB.
