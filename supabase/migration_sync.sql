-- ============================================================
-- MIGRASI SUPABASE: KOLOM SINKRONISASI DATABASE LOKAL (MINI PC)
-- Jalankan SEKALI di Supabase Dashboard -> SQL Editor -> Run.
-- Aman dijalankan ulang dan tidak menghapus data yang sudah ada.
-- ============================================================

-- 1. Waktu perubahan terakhir kendaraan: menentukan data mana yang lebih baru
--    saat kendaraan diubah di Mini PC dan di Supabase/Netlify pada waktu berdekatan.
ALTER TABLE public.registered_vehicles
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

CREATE OR REPLACE FUNCTION public.set_updated_at() RETURNS trigger AS $$
BEGIN
  NEW.updated_at = NOW();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_registered_vehicles_updated_at ON public.registered_vehicles;
CREATE TRIGGER trg_registered_vehicles_updated_at
  BEFORE UPDATE ON public.registered_vehicles
  FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

-- 2. ID unik log dari Mini PC: mencegah log terkirim dobel saat pengiriman diulang.
ALTER TABLE public.vehicle_logs
  ADD COLUMN IF NOT EXISTS client_uuid UUID UNIQUE;

-- 3. Status perintah buka gerbang yang kedaluwarsa (dikirim saat Mini PC offline)
COMMENT ON COLUMN public.gate_commands.status IS 'PENDING, EXECUTED, EXPIRED';

-- 4. Kategori kendaraan: tambah OTHERS (selain STUDENT, LECTURER, ACADEMIC COMMUNITY)
ALTER TABLE public.registered_vehicles DROP CONSTRAINT IF EXISTS registered_vehicles_category_check;
ALTER TABLE public.registered_vehicles ADD CONSTRAINT registered_vehicles_category_check
  CHECK (category IN ('STUDENT', 'LECTURER', 'ACADEMIC COMMUNITY', 'OTHERS'));

-- 5. Security Notification terdokumentasi di tabel security_alerts (menggantikan alert_states)
DROP TABLE IF EXISTS public.alert_states;

CREATE TABLE IF NOT EXISTS public.security_alerts (
  log_uuid UUID PRIMARY KEY,                   -- = vehicle_logs.client_uuid (log asal notifikasi)
  created_at TIMESTAMPTZ NOT NULL,             -- waktu kejadian (sama dengan log)
  alert_type VARCHAR(20) NOT NULL CHECK (alert_type IN ('UNREGISTERED', 'RFID_MISMATCH', 'RFID_TIMEOUT', 'MANUAL_OPEN', 'OCR_LOW')),
  severity VARCHAR(10) NOT NULL,               -- 'danger' / 'warning' / 'info'
  title VARCHAR(150) NOT NULL,
  description TEXT,
  plate VARCHAR(20),
  rfid_uid VARCHAR(50),                        -- kartu yang di-tap (kendaraan belum terdaftar)
  confidence NUMERIC(5, 2)
);

-- Project yang sempat memakai versi dengan kolom status: buang kolom & trigger yang tidak dipakai
DROP TRIGGER IF EXISTS trg_security_alerts_updated_at ON public.security_alerts;
DROP INDEX IF EXISTS public.idx_security_alerts_updated;
ALTER TABLE public.security_alerts
  DROP COLUMN IF EXISTS is_read,
  DROP COLUMN IF EXISTS dismissed,
  DROP COLUMN IF EXISTS updated_at;

-- Daftar jenis notifikasi (tambah RFID_TIMEOUT: plat terbaca tetapi kartu tidak di-tap)
ALTER TABLE public.security_alerts DROP CONSTRAINT IF EXISTS security_alerts_alert_type_check;
ALTER TABLE public.security_alerts ADD CONSTRAINT security_alerts_alert_type_check
  CHECK (alert_type IN ('UNREGISTERED', 'RFID_MISMATCH', 'RFID_TIMEOUT', 'MANUAL_OPEN', 'OCR_LOW'));

CREATE INDEX IF NOT EXISTS idx_security_alerts_created ON public.security_alerts (created_at DESC);

ALTER TABLE public.security_alerts ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Allow public read security_alerts" ON public.security_alerts;
DROP POLICY IF EXISTS "Allow public insert security_alerts" ON public.security_alerts;
DROP POLICY IF EXISTS "Allow public update security_alerts" ON public.security_alerts;
CREATE POLICY "Allow public read security_alerts" ON public.security_alerts FOR SELECT USING (true);
CREATE POLICY "Allow public insert security_alerts" ON public.security_alerts FOR INSERT WITH CHECK (true);

-- 6. TABEL SYSTEM STATUS (kondisi gerbang saat ini untuk halaman HMI Netlify)
--    Fungsi set_updated_at() dibuat di bagian 1 file ini.
--     Satu baris per gerbang (gate_id = config.GATE_ID). Ditimpa Mini PC setiap ada perubahan
--     dan minimal tiap STATUS_HEARTBEAT detik. Bukan riwayat: tidak disimpan di database lokal.
--     seq naik setiap kiriman; HMI menganggap Mini PC offline bila seq tidak berubah > ~15 detik.
CREATE TABLE IF NOT EXISTS public.system_status (
  gate_id VARCHAR(20) PRIMARY KEY,
  seq BIGINT NOT NULL DEFAULT 0,
  state JSONB NOT NULL DEFAULT '{}'::jsonb,    -- snapshot SystemStatus (sensor, palang, LCD, tahap proses)
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW() -- jam server Supabase (bukan jam Mini PC)
);

DROP TRIGGER IF EXISTS trg_system_status_updated_at ON public.system_status;
CREATE TRIGGER trg_system_status_updated_at
  BEFORE UPDATE ON public.system_status
  FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

ALTER TABLE public.system_status ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Allow public read system_status" ON public.system_status;
DROP POLICY IF EXISTS "Allow public insert system_status" ON public.system_status;
DROP POLICY IF EXISTS "Allow public update system_status" ON public.system_status;
CREATE POLICY "Allow public read system_status" ON public.system_status FOR SELECT USING (true);
CREATE POLICY "Allow public insert system_status" ON public.system_status FOR INSERT WITH CHECK (true);
CREATE POLICY "Allow public update system_status" ON public.system_status FOR UPDATE USING (true);

-- 7. Role akun dashboard: hanya ADMIN dan USER (role lama SATPAM / lainnya -> USER)
--    ADMIN: semua halaman. USER: Dashboard, Trendline, Vehicle Log, HMI.
ALTER TABLE public.users DROP CONSTRAINT IF EXISTS users_role_check;
UPDATE public.users SET role = 'USER' WHERE UPPER(role) <> 'ADMIN';
UPDATE public.users SET role = 'ADMIN' WHERE UPPER(role) = 'ADMIN';
ALTER TABLE public.users ADD CONSTRAINT users_role_check CHECK (role IN ('ADMIN', 'USER'));

-- 8. Zona waktu Jakarta (WIB / UTC+7) & presisi timestamp tepat detik (TIMESTAMPTZ(0), tanpa mikrodetik)
ALTER DATABASE postgres SET timezone TO 'Asia/Jakarta';
ALTER ROLE postgres SET timezone TO 'Asia/Jakarta';
ALTER ROLE authenticator SET timezone TO 'Asia/Jakarta';
ALTER ROLE anon SET timezone TO 'Asia/Jakarta';
ALTER ROLE authenticated SET timezone TO 'Asia/Jakarta';

ALTER TABLE public.users
  ALTER COLUMN created_at TYPE TIMESTAMPTZ(0) USING pg_catalog.date_trunc('second', created_at),
  ALTER COLUMN created_at SET DEFAULT NOW()::TIMESTAMPTZ(0);

ALTER TABLE public.registered_vehicles
  ALTER COLUMN created_at TYPE TIMESTAMPTZ(0) USING pg_catalog.date_trunc('second', created_at),
  ALTER COLUMN created_at SET DEFAULT NOW()::TIMESTAMPTZ(0),
  ALTER COLUMN updated_at TYPE TIMESTAMPTZ(0) USING pg_catalog.date_trunc('second', updated_at),
  ALTER COLUMN updated_at SET DEFAULT NOW()::TIMESTAMPTZ(0);

ALTER TABLE public.vehicle_logs
  ALTER COLUMN created_at TYPE TIMESTAMPTZ(0) USING pg_catalog.date_trunc('second', created_at),
  ALTER COLUMN created_at SET DEFAULT NOW()::TIMESTAMPTZ(0);

ALTER TABLE public.gate_commands
  ALTER COLUMN created_at  TYPE TIMESTAMPTZ(0) USING pg_catalog.date_trunc('second', created_at),
  ALTER COLUMN created_at  SET DEFAULT NOW()::TIMESTAMPTZ(0),
  ALTER COLUMN executed_at TYPE TIMESTAMPTZ(0) USING pg_catalog.date_trunc('second', executed_at);

ALTER TABLE public.security_alerts
  ALTER COLUMN created_at TYPE TIMESTAMPTZ(0) USING pg_catalog.date_trunc('second', created_at);

ALTER TABLE public.system_status
  ALTER COLUMN updated_at TYPE TIMESTAMPTZ(0) USING pg_catalog.date_trunc('second', updated_at),
  ALTER COLUMN updated_at SET DEFAULT NOW()::TIMESTAMPTZ(0);

CREATE OR REPLACE FUNCTION public.set_updated_at() RETURNS trigger
LANGUAGE plpgsql
SET search_path = ''
AS $$
BEGIN
  NEW.updated_at := pg_catalog.date_trunc('second', pg_catalog.now());
  RETURN NEW;
END;
$$;
