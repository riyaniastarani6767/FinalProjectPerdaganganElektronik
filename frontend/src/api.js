import { reactive } from 'vue'
import { auth, logout } from './auth'

// ===== Koneksi ke backend Flask =====
export const API = (import.meta.env.VITE_API_URL || 'http://localhost:5000').replace(/\/$/, '')

async function panggil(method, path, body) {
  const headers = { Authorization: 'Bearer ' + auth.token }
  if (body) headers['Content-Type'] = 'application/json'
  const res = await fetch(API + path, { method, headers, body: body ? JSON.stringify(body) : undefined })
  const data = await res.json().catch(() => ({}))
  if (res.status === 401 && path !== '/api/login') {
    // token habis masa berlakunya: kembali ke halaman login
    logout()
    if (window.location.pathname !== '/login') window.location.href = '/login'
  }
  if (!res.ok) throw new Error(data.error || `Terjadi kesalahan (${res.status})`)
  return data
}

// Batas ukuran satu request ke Vercel sekitar 4,5 MB, jadi file dikirim per potongan 3 MB
const UKURAN_POTONGAN = 3 * 1024 * 1024

export const api = {
  login: (username, password) => panggil('POST', '/api/login', { username, password }),
  status: () => panggil('GET', '/api/status'),
  dashboard: () => panggil('GET', '/api/dashboard'),
  pakaiBawaan: () => panggil('POST', '/api/dataset/bawaan'),
  preprocess: (id) => panggil('POST', '/api/preprocess', { dataset_id: id }),
  evaluasi: () => panggil('GET', '/api/evaluasi'),
  opsi: () => panggil('GET', '/api/opsi'),
  prediksi: (model, data) => panggil('POST', '/api/predict', { model, data }),

  // Unggah file: kirim isi file per potongan, lalu minta backend memeriksa isinya
  async unggah(file, kemajuan = () => {}) {
    const { id } = await panggil('POST', '/api/upload/mulai', { nama_file: file.name })
    const teks = await file.text()
    const jumlah = Math.max(1, Math.ceil(teks.length / UKURAN_POTONGAN))
    for (let ke = 0; ke < jumlah; ke++) {
      await panggil('POST', '/api/upload/bagian', { id, ke, isi: teks.slice(ke * UKURAN_POTONGAN, (ke + 1) * UKURAN_POTONGAN) })
      kemajuan(Math.round(((ke + 1) / jumlah) * 100))
    }
    return panggil('POST', '/api/upload/inspect', { id, nama_file: file.name })
  },

  // Unduh data bersih: diambil per bagian 20.000 baris, lalu digabung menjadi satu file CSV
  async unduh(id) {
    let isi = ''
    let nama = 'data_bersih.csv'
    for (let bagian = 0, total = 1; bagian < total; bagian++) {
      const j = await panggil('GET', `/api/download/${id}?bagian=${bagian}`)
      isi += j.csv
      total = j.total_bagian
      nama = j.nama
    }
    const url = URL.createObjectURL(new Blob([isi], { type: 'text/csv' }))
    const a = document.createElement('a')
    a.href = url
    a.download = nama
    a.click()
    URL.revokeObjectURL(url)
  }
}

// ===== Data bersama antarhalaman =====
export const store = reactive({
  dataset: null, // dataset aktif (data bawaan atau hasil unggahan)
  async muatStatus() {
    if (!auth.masuk) return
    try { this.dataset = (await api.status()).dataset } catch { this.dataset = null }
  }
})

// ===== Format angka dan label =====
export const ribuan = (n) => (n == null ? '-' : Math.round(n).toLocaleString('id-ID'))
export const desimal = (x, d = 2) => (x == null ? '-' : Number(x).toFixed(d).replace('.', ','))
export const persen = (x, d = 2) => (x == null ? '-' : desimal(x, d) + '%')
export const euro = (x) => {
  if (x == null) return '-'
  if (x >= 1e6) return '€' + desimal(x / 1e6, 2) + ' jt'
  return '€' + desimal(x, 2)
}

export const LABEL_FITUR = {
  country: 'Negara asal', agent: 'Agen', required_car_parking_spaces: 'Tempat parkir',
  total_of_special_requests: 'Special request', market_segment: 'Segmen pasar', lead_time: 'Lead time',
  adr: 'ADR', customer_type: 'Tipe pelanggan', arrival_date_month: 'Bulan kedatangan',
  distribution_channel: 'Channel distribusi', previous_cancellations: 'Riwayat batal',
  previous_bookings_not_canceled: 'Riwayat tidak batal', total_malam: 'Total malam', total_tamu: 'Total tamu',
  deposit_type: 'Tipe deposit', hotel: 'Hotel', meal: 'Paket makan', reserved_room_type: 'Tipe kamar',
  is_repeated_guest: 'Tamu berulang', punya_company: 'Pemesan perusahaan', days_in_waiting_list: 'Hari daftar tunggu'
}
