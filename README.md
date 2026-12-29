# Olahraga Harian

Aplikasi web PWA (Flask + SQLite) berbasis tugas harian, dengan animasi ringan "rasa hidup", mascot Kagzi (DotLottie), efek suara, dan fitur statistik (Total XP, streak terpanjang, grafik 30 hari terakhir).

## Cara menjalankan lokal

    pip install -r requirements.txt
    python app.py

Aplikasi berjalan di 0.0.0.0:5000 (debug mode). Database ada di database.db di folder proyek (path portabel).

## Deploy ke Vercel dengan Turso

Atur environment variable berikut di project Vercel:

    TURSO_DATABASE_URL=libsql://nama-db-org.turso.io
    TURSO_AUTH_TOKEN=<token database dari `turso db tokens create nama-db`>

Jika keduanya ada, `get_db()` otomatis memakai Turso HTTP API (`/v2/pipeline`) — tidak perlu driver native, cocok untuk serverless Vercel. Jika tidak ada, aplikasi fallback ke `database.db` (SQLite lokal) untuk development. `app` diekspos sebagai WSGI callable sehingga Vercel/Gunicorn dapat langsung mengimpor `app.py` tanpa menjalankan `app.run()`.

## Fitur singkat

- Rotasi latihan harian (Senin-Minggu) dengan 2-3 latihan per hari, pilihan level Pemula / Menengah / Lanjut (tersimpan di localStorage), dan estimasi durasi per latihan.
- Streak, total XP (+10 per completion), riwayat 7 hari.
- Animasi CSS/JS ringan: progress bar berkilau, angka bergulir, kartu muncul bertahap (rise-in), background mengalir perlahan, hover kartu.
- Ekstra: suara sintetis via Web Audio API (playChime saat tombol SELESAI!, playPop saat maskot muncul), dengan tombol mute (speaker/speaker-off), grafik 30 hari terakhir (CSS saja), dan tombol debug "Reset hari ini" (butuh konfirmasi). Suara hanya diputar setelah interaksi user.
- Mascot Kagzi (DotLottie) dengan interaksi drag, click, dan gelembung pesan sesuai streak.

## Backup database.db (PythonAnywhere)

Cara termudah saat aplikasi di-deploy di PythonAnywhere:

1. Buka PythonAnywhere dan login.
2. Buka menu Files (kelola file di server web).
3. Navigasi ke folder aplikasi (misalnya /home/username/olahraga-harian atau folder tempat database.db berada).
4. Klik kanan database.db, lalu pilih Download (atau Download yang ada).
5. Simpan file database.db di komputer lokal.

Alternatif: jika ada akses shell via SSH (WebSSH), gunakan scp/sftp untuk mengambil database.db.

Catatan: jangan meng-overwrite database.db yang ada di folder lokal kecuali memang ingin membackup/migrasi. Backup ini aman karena database.db hanya berisi tabel completions.

Jika aplikasi berjalan lokal, tombol "Download database" di halaman Developer (`/developer`) juga dapat langsung mengunduh `database.db` via `/download-db`.
