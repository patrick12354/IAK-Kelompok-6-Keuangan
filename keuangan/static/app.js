// Keuangan · perilaku tampilan. Semua tombol memanggil server Keuangan, bukan sistem lain.
(() => {
  const NAMA = { crm: "CRM", scm: "SCM", hrm: "HRM" };

  // ---------- toast ----------
  function toast(judul, sub = "", jenis = "ok", lama = 6000) {
    const box = document.querySelector(".toasts");
    const el = document.createElement("div");
    el.className = `toast ${jenis}`;
    el.setAttribute("role", "status");
    const ikon = document.getElementById(`ikon-toast-${jenis}`);
    el.innerHTML = `<span class="t-ic">${ikon ? ikon.innerHTML : ""}</span><div><b></b><span class="sub"></span></div>`;
    el.querySelector("b").textContent = judul;
    el.querySelector(".sub").textContent = sub;
    if (!sub) el.querySelector(".sub").remove();
    box.appendChild(el);
    // timer berhenti saat tab tersembunyi, supaya pesan tidak hilang tanpa terbaca
    let sisa = lama, mulai = Date.now(), timer;
    const jalan = () => { mulai = Date.now(); timer = setTimeout(tutup, sisa); };
    const tutup = () => { el.classList.add("keluar"); setTimeout(() => el.remove(), 160); };
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) { clearTimeout(timer); sisa -= Date.now() - mulai; } else jalan();
    });
    el.addEventListener("click", tutup);
    jalan();
  }
  window.toast = toast;

  // pesan yang ditunda sampai halaman dimuat ulang
  const tunda = sessionStorage.getItem("toast");
  if (tunda) {
    sessionStorage.removeItem("toast");
    const t = JSON.parse(tunda);
    toast(t.judul, t.sub, t.jenis, 8000);
  }
  function muatUlang(judul, sub, jenis) {
    sessionStorage.setItem("toast", JSON.stringify({ judul, sub, jenis }));
    location.reload();
  }

  // ---------- dialog konfirmasi ----------
  const dlg = document.getElementById("konfirmasi");
  function konfirmasi(judul, teks, label = "Lanjutkan", bahaya = false) {
    return new Promise((ok) => {
      dlg.querySelector("h3").textContent = judul;
      dlg.querySelector("p").textContent = teks;
      const btn = dlg.querySelector("[data-ya]");
      btn.textContent = label;
      btn.className = bahaya ? "btn btn-danger-solid" : "btn btn-primary";
      const ic = dlg.querySelector(".m-ic");
      ic.style.background = bahaya ? "var(--red-soft)" : "";
      ic.style.color = bahaya ? "var(--red)" : "";
      dlg.returnValue = "";
      dlg.showModal();
      dlg.addEventListener("close", () => ok(dlg.returnValue === "ya"), { once: true });
    });
  }

  // ---------- ringkasan hasil panggilan balik ----------
  function ringkasPanggilan(p, tujuan = "Sistem asal") {
    if (!p) return { sub: "", jenis: "ok" };
    if (p.ok) return { sub: `${tujuan} sudah diberi tahu (status ${p.status_code}).`, jenis: "ok" };
    return { sub: `${p.pesan}. Panggilan disimpan, pakai tombol Kirim ulang di Log API.`, jenis: "warn" };
  }

  async function kirim(url, opsi = {}) {
    const r = await fetch(url, {
      method: opsi.method || "POST",
      headers: { "Content-Type": "application/json" },
      body: opsi.body ? JSON.stringify(opsi.body) : undefined,
    });
    if (r.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search); return new Promise(() => {}); }
    let data = {};
    try { data = await r.json(); } catch (_) { /* respons kosong */ }
    return { ok: r.ok, status: r.status, data };
  }

  // ---------- tombol aksi ----------
  const AKSI = {
    async "bayar-invoice"(btn) {
      const { id, jumlah, nama } = btn.dataset;
      if (!(await konfirmasi(`Bayar ${id}?`, `Catat penerimaan ${jumlah} dari ${nama} (simulasi). Setelah tersimpan, Keuangan memberi tahu CRM untuk mengaktifkan langganan.`, "Bayar"))) return;
      return jalankan(btn, `/ui/api/invoice/${id}/bayar`, {}, (d) => {
        const p = ringkasPanggilan(d.panggilan, "CRM");
        return [`${id} lunas · ${d.jurnal_id} dibuat`, p.sub, p.jenis];
      });
    },
    async "bayar-utang"(btn) {
      const { id, jumlah, nama, tujuan } = btn.dataset;
      const ke = tujuan ? ` Setelah tersimpan, Keuangan memberi tahu ${tujuan}.` : "";
      if (!(await konfirmasi(`Bayar ${id}?`, `Catat pembayaran ${jumlah} ke ${nama} (simulasi).${ke}`, "Bayar"))) return;
      return jalankan(btn, `/ui/api/utang/${id}/bayar`, {}, (d) => {
        const p = ringkasPanggilan(d.panggilan, tujuan);
        return [`${id} dibayar · ${d.jurnal_id} dibuat`, p.sub, p.jenis];
      });
    },
    async "bayar-semua"(btn) {
      const { url, n, total, jenis, tujuan } = btn.dataset;
      const ke = tujuan ? ` Setiap dokumen punya jurnal sendiri, lalu ${tujuan} diberi tahu satu per satu.` : " Setiap dokumen punya jurnal sendiri.";
      if (!(await konfirmasi(`Bayar semua ${jenis}?`, `Catat pembayaran ${n} ${jenis} sebesar ${total} (simulasi).${ke}`, `Bayar ${n} ${jenis}`))) return;
      return jalankan(btn, url, {}, (d) => {
        const catatan = [];
        if (d.gagal.length) catatan.push(`${d.gagal.length} gagal: ${d.gagal.map((g) => `${g.id} (${g.error})`).join("; ")}`);
        if (d.panggilan_gagal) catatan.push(`${d.panggilan_gagal} panggilan ke ${tujuan} gagal dan masuk antrean, cek Log API`);
        const judul = d.jumlah ? `${d.jumlah} ${jenis} dibayar` : `Tidak ada ${jenis} yang dibayar`;
        const jenisToast = d.gagal.length && !d.jumlah ? "bad" : (d.gagal.length || d.panggilan_gagal ? "warn" : "ok");
        return [judul, catatan.join(". ") || (tujuan ? `${tujuan} sudah diberi tahu untuk semua dokumen.` : "Semua tercatat di jurnal."), jenisToast];
      });
    },
    async "jatuh-tempo"(btn) {
      const input = document.getElementById("tanggal-acuan");
      const tanggal = input ? input.value : "";
      return jalankan(btn, "/ui/api/jatuh-tempo", { tanggal }, (d) => {
        const n = d.diproses.length;
        if (!n) return ["Tidak ada invoice yang lewat jatuh tempo", `Tanggal acuan ${d.tanggal_acuan}.`, "ok"];
        const gagal = d.diproses.filter((x) => !x.panggilan.ok).length;
        return [`${n} invoice ditandai lewat jatuh tempo`,
          gagal ? `${gagal} panggilan penangguhan ke CRM gagal, cek Log API.` : "CRM diminta menangguhkan langganan terkait.",
          gagal ? "warn" : "ok"];
      });
    },
    async "kirim-ulang"(btn) {
      return jalankan(btn, `/ui/api/kirim-ulang/${btn.dataset.id}`, {}, (d) =>
        d.ok ? ["Kirim ulang berhasil", `Status ${d.status_code}.`, "ok"] : ["Kirim ulang masih gagal", d.pesan, "bad"]);
    },
    async reset(btn) {
      if (!(await konfirmasi("Reset data demo?", "Semua invoice, utang, pembayaran, jurnal, dan log Keuangan dihapus, lalu akun dan saldo awal dimuat ulang. Tindakan ini tidak bisa dibatalkan.", "Reset data", true))) return;
      return jalankan(btn, "/ui/api/reset", {}, () => ["Data demo Keuangan direset", "Kas kembali Rp2.000.000.000.", "ok"]);
    },
  };

  async function jalankan(btn, url, body, pesan) {
    btn.classList.add("loading");
    try {
      const r = await kirim(url, { body });
      if (!r.ok) {
        btn.classList.remove("loading");
        toast(`Gagal (${r.status})`, r.data.error || "Server Keuangan menolak permintaan.", "bad", 9000);
        return;
      }
      const [j, s, k] = pesan(r.data);
      muatUlang(j, s, k);
    } catch (e) {
      btn.classList.remove("loading");
      toast("Server Keuangan tidak menjawab", String(e), "bad");
    }
  }

  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-aksi]");
    if (!btn) return;
    e.preventDefault();
    const f = AKSI[btn.dataset.aksi];
    if (f) f(btn);
  });

  // ---------- rekening pemasok (halaman detail royalti & lisensi) ----------
  const rek = document.querySelector("[data-rekening]");
  if (rek) {
    const out = rek.querySelector(".isi");
    const tombol = document.querySelector("[data-butuh-rekening]");
    const muat = async (segar = false) => {
      out.textContent = "Mengambil rekening dari SCM…";
      rek.querySelector(".dot").className = "dot";
      if (tombol) tombol.disabled = true;
      const r = await kirim(`/ui/api/utang/${rek.dataset.rekening}/rekening${segar ? "?segar=1" : ""}`, { method: "GET" });
      if (r.ok) {
        out.textContent = r.data.rekening;
        rek.querySelector(".dot").className = "dot ok";
        if (tombol) tombol.disabled = false;
      } else {
        out.textContent = `${r.data.error || "gagal"}. Tombol Bayar dinonaktifkan sampai rekening berhasil diambil.`;
        rek.querySelector(".dot").className = "dot bad";
      }
    };
    rek.querySelector("[data-muat]").addEventListener("click", () => muat(true));
    muat();
  }

  // ---------- indikator koneksi ----------
  async function cekKoneksi() {
    try {
      const r = await fetch("/ui/api/koneksi");
      const data = await r.json();
      for (const h of data) {
        document.querySelectorAll(`[data-koneksi="${h.mitra}"]`).forEach((el) => {
          el.querySelector(".dot").className = `dot ${h.ok ? "ok" : "bad"}`;
          el.title = h.ok ? `${NAMA[h.mitra]} hidup (${h.ms} ms)` : `${NAMA[h.mitra]}: ${h.pesan || "status " + h.status_code}`;
        });
      }
      const hidup = data.filter((h) => h.ok).length;
      const mati = data.filter((h) => !h.ok).map((h) => NAMA[h.mitra]);
      document.querySelectorAll("[data-koneksi-ringkas]").forEach((el) => {
        el.innerHTML = `<b style="color:var(--ink)">${hidup}/${data.length} hidup</b><br>${mati.length ? mati.join(", ") + " mati" : "semua normal"}`;
      });
    } catch (_) { /* server Keuangan sendiri mati */ }
  }
  cekKoneksi();
  setInterval(cekKoneksi, 10000);

  // ---------- log API langsung ----------
  const tabelLog = document.querySelector("[data-log-live]");
  if (tabelLog) {
    let terakhir = Number(tabelLog.dataset.terakhir || 0);
    setInterval(async () => {
      if (!document.getElementById("live")?.checked) return;
      const r = await fetch(`/ui/api/log?setelah=${terakhir}`);
      const d = await r.json();
      if (d.log.length) {
        // cara paling sederhana dan konsisten dengan render server: muat ulang tabel
        location.reload();
      }
      terakhir = d.log[0]?.id || terakhir;
    }, 3000);
  }
})();
