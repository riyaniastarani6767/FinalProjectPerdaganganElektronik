// Login lewat backend: password dicek di server (koleksi pengguna di MongoDB),
// lalu browser menyimpan token yang dikirim di setiap permintaan ke backend.
import { reactive } from 'vue'

const KUNCI = 'hotelguard_sesi'

function bacaSesi() {
  try { return JSON.parse(localStorage.getItem(KUNCI)) || null } catch { return null }
}

const sesi = bacaSesi()
export const auth = reactive({ masuk: !!sesi, token: sesi?.token || '', nama: sesi?.nama || '' })

export function simpanSesi(token, nama) {
  Object.assign(auth, { masuk: true, token, nama })
  try { localStorage.setItem(KUNCI, JSON.stringify({ token, nama })) } catch { /* sesi hanya berlaku selama tab terbuka */ }
}

export function logout() {
  Object.assign(auth, { masuk: false, token: '', nama: '' })
  try { localStorage.removeItem(KUNCI) } catch { /* abaikan */ }
}
