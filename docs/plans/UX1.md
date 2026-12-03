# UX1 — Rejected hatırlanır, Interview aşamaları, Learning takvimi · Teknik plan (Design fazı)

## Context
Fatih'in UX istekleri (2026-12-03). Prototip üzerinden denendi ve onaylandı:
https://claude.ai/artifact/GZ8LdJMWFLWGLCKio2h3Lw (Version 6).

1. Board'da Rejected "Show" ile açılınca, sayfa yeniden açıldığında yine açık gelsin. Kullanıcı değiştirene kadar seçimi kalsın.
2. Interview sütunu birden fazla **aşamaya** bölünebilsin (ör. HR interview, Technical interview, Final). Aşama eklenir, yeniden adlandırılır, sürüklenerek sıralanır, silinir. Saved / Applied / Offer / Rejected sabit kalır.
3. Learning görevleri **Plan kartının içinde** ay ve hafta takviminde görünsün. Ayrı bir sayfa olmayacak.

Üç iş birbirinden bağımsız. Her biri ayrı issue, ayrı branch ve ayrı PR olur. Sıra: A → B → C.

### Fatih'in prototipte verdiği kararlar
- Aşama sadece Interview'a eklenir; "Counts as" seçimi yok. Diğer dört sütunun menüsü yoktur ve sürüklenmez.
- Aşama eklemek için ayrı bir "Add stage" düğmesi yok. Interview grubunun en sağında ince, kesikli bir **+** sütunu var (tooltip "Add interview stage").
- Interview aşamaları başlıklarından sürüklenerek sıralanır. `⋯` menüsünde sadece **Rename** ve **Delete stage** var.
- Modallarda Enter ana işlemi yapar (Cancel formu göndermez).
- Takvim Plan kartında: List / Calendar ikon düğmesi, Week / Month, hedef filtresi takvimde de geçerli. Güne tıklayınca o günün görevleri altta listelenir (iki görünümde de). "Job steps" çipi başvuruların Interview ve Next step'lerini gösterir ya da gizler. Bir görevi başka güne sürüklemek tarihini değiştirir.

---

## A · Rejected açık/kapalı hatırlanır (issue: "Remember the Rejected column toggle")

### Kabul kriterleri
1. Rejected "Show" ile açılınca, sayfa yeniden yüklenip ya da başka sayfadan dönülünce açık gelir; "Hide" ile kapatılınca kapalı gelir.
2. İlk çizim sunucudan doğru gelir (açılırken kapanıp açılma, yani "zıplama" yok).
3. Hiç seçim yapılmamışsa SPEC'teki gibi kapalı.

### Tasarım (D-217)
- D-216'daki sidebar kalıbı: `board_rejected` cookie'si (`open` / `closed`, 1 yıl, `Path=/`, `SameSite=Lax`). `templating.py`'de `sidebar_context`'in yanına bir context processor (`board_rejected_context`) eklenir: sadece tam olarak `open`'ı kabul eder ve `rejected_open` döner.
- `applications/index.html`: `data-rejected` ilk değerini sunucu basar. `app.js` `board` Alpine verisi `rejectedOpen`'ı bu attribute'tan başlatır, `toggleRejected()` cookie'yi yazar.
- `localStorage` seçilmedi: sunucu ilk çizimde bilemez, sütun zıplar (D-216 ile aynı gerekçe).

### Testler
- `board_rejected=open` cookie'siyle `/` → `data-rejected="open"`; cookie yok ya da başka bir değer → `closed`.

---

## B · Interview aşamaları (issue: "Interview stages on the board")

### Kabul kriterleri
1. Her kullanıcının en az bir Interview aşaması vardır. Mevcut kullanıcılar ve başvurular migration ile "Interview" adlı aşamaya alınır.
2. **+** sütunu modal açar (tek alan: Name). Enter kaydeder. Ad 1–30 karakter ve kullanıcının canlı aşamaları arasında büyük/küçük harf farkı gözetmeden tekildir. En fazla **8** aşama. Yeni aşama Interview grubunun sonuna eklenir; toast.
3. `⋯` → Rename: başlık yerinde input olur. Enter ya da odak kaybı kaydeder, Esc vazgeçer. Kurallar 2'deki gibi; hata toast'ta.
4. Aşamalar başlıklarından sürüklenerek sıralanır. Bırakılan yer imlecin yatay konumundan hesaplanır: boşluğa ya da **+** sütununa bırakmak en sona koyar. Board kenarında otomatik kayar. Kart sürükleme etkilenmez.
5. `⋯` → Delete stage: modalda kartlar varsa "Move its n jobs to" seçimi (diğer Interview aşamaları). Kartlar, **arşivliler dahil**, hedefin sonuna taşınır (yoksa Restore onları gizli bir sütuna koyardı); aşama gizlenir; toast + **Undo**. Undo, o arada aynı adla yeni bir aşama açıldıysa ya da 8 sınırı doluysa yapılmaz (toast "Nothing to undo." / sebebi). Son aşamada Delete devre dışı ve "Interview keeps at least one stage." notu var.
6. Kart iki Interview aşaması arasında sürüklenince durum Interview kalır: belge kilidi, Next step ve Interview prep değişmez. Timeline'a "Moved to Technical interview" yazılır, toast + Undo; Interview modalı yeni turun tarihi için açılır (atlanabilir).
7. Karta başka bir durumdan bir Interview aşamasına sürüklenince durum Interview olur ve kart o aşamaya girer (bugünkü kurallar + Interview modalı). Detay sayfasındaki durum seçici ya da MCP ile Interview'a geçen kart ilk aşamaya girer; Interview'dan çıkınca aşaması boşalır.
8. Sütunların altında **+ Add job** yok (Fatih, 2026-12-03): iş eklemek üstteki Add job düğmesiyle, bugünkü gibi.
9. Liste görünümünde Interview satırının durum hücresi aşama adını gösterir ("Interview · HR interview"; tek aşama varsa sadece "Interview"). Özet kartlarında Interview bütün aşamaları sayar.
10. Detay sayfasındaki durum seçicide Interview yerine aşamalar listelenir ("Interview · HR interview" …).
11. Export'ta `interview_stages` var; hesap silmede aşamalar da silinir.
12. Her sorgu `user_id` ile filtreli; başka kullanıcının aşamasına erişim 404.

### Tasarım (D-218)
**Model** `InterviewStage` (`app/models/interview_stage.py`, tablo `interviewstage`):
`id`, `user_id` (FK user, `ondelete=CASCADE`, index), `name` (≤ 30), `position` (int), `deleted_at` (`datetime_column(nullable=True)`), `created_at`, `updated_at`.
`Application.interview_stage_id: int | None` (FK `interviewstage.id`, `ondelete=SET NULL`, index). Sadece `status == "interview"` iken dolu, diğer durumlarda `None`.
Timeline şablonuna yeni `stage_changed` olayının etiketi eklenir ("Moved to {stage}").

**Migration 0028:** tabloyu oluşturur; FK'li kolonu SQLite için `batch_alter_table` ile ekler (0025 gibi). Veri adımı `sa.table()` / `sa.select` ile yazılır (Postgres'te `user` ayrılmış kelime, ham SQL yok): her kullanıcıya bir "Interview" aşaması (position 0), Interview durumundaki her başvuru, arşivliler dahil, o aşamaya bağlanır. Downgrade kolonu ve tabloyu kaldırır.

**Varsayılan aşamanın oluşması (okuma yolunda yazma yok):** yeni hesapta `auth_service` kayıt işlemi aynı transaction'da "Interview" aşamasını oluşturur; `seed_demo.py` ve test fixture'ları da. Yazma yolları (`move`, `create`, Undo) tek bir `first_stage(session, user)` kullanır: varsa ilk canlı aşama, yoksa oluşturur (eski/bozuk veri için emniyet). Okumalar (board, liste, export, MCP) asla commit etmez; aşama yoksa Interview sütunu varsayılan adla boş çizilir.

**Servis** `app/services/stage_service.py`:
- `stages(session, user)`: canlı aşamalar, `position` sırasıyla (sadece okur).
- `create`, `rename`, `reorder(ids)`, `delete(stage, target)` (soft delete; `deleted_at` + kartları taşı) ve `undo_delete(token)`.
- `reorder`: liste kullanıcının bütün canlı aşamalarını tam olarak birer kez içermeli; eksik, fazla, tekrar ya da başkasının id'si → **422**, hiçbir şey değişmez.
- Ad karşılaştırması `application_service.search_key` ile yapılır (D-067: "İ" sorunu).
- Silmenin Undo'su: imzalı token (aşama id'si + taşınan kart id'leri). Aşama hâlâ silinmişse geri gelir. Kartlardan sadece hâlâ hedef aşamada ve Interview durumunda olanlar geri taşınır; iki sütun da yeniden numaralanır (D-063). 8 sınırı ve ad çakışması geri gelişte de kontrol edilir.
- **Temizlik:** her aşama silmede, `trash_service.KEEP`'ten eski soft-deleted aşamalar kalıcı silinir (onlara bağlı başvuru yok: kartlar silinirken taşındı). Böylece satırlar sınırsız büyümez ve silinmiş adlar sonsuza kadar kalmaz (D-086). `trash_service` yerine `deleted_at` seçildi, çünkü Undo kartların taşınmasını da geri almalı ve aşama satırı küçük; D-218'e yazılır.
- Rename ve reorder'da Undo yok (elle kolayca geri alınır, prototipteki gibi).

**Board** (`application_service`):
- Sütun anahtarı: `saved`, `applied`, `interview-<stage_id>`, `offer`, `rejected`. `board()` sıralı sütun listesi döner (`key`, `status`, `stage`, kartlar).
- `column_of(session, user, status, stage_id=None)`: Interview'da aşamaya göre filtreler. `position` artık sütun (aşama) içindedir.
- **Bütün çağıranlar** sütun = (status, stage_id) ile çalışır, yoksa aşama içinde pozisyonlar çakışır ya da boşluk kalır (D-063): `create`, `move`, `_place` (aşamayı da yazar ya da boşaltır), `note()` (index), `archive`, `restore`, `set_interview` (`move` çağırıyor), "undo add" yeniden numaralaması (`application_service.py:757`). Adım 2'nin ilk işi bu listeyi `grep column_of` ile doğrulamak.
- `move(..., status, stage_id=None, after_id=None)`: Interview'a girerken verilen aşama (sahibi kontrol edilir, canlı olmalı), yoksa mevcut aşama, o da yoksa `first_stage`. Aynı durumda farklı aşama: `stage_changed` olayı (mesaj: aşama adı), durum kuralları çalışmaz. Interview'dan çıkış: `interview_stage_id = None`.
- `create(status=..., stage_id=...)` aynı kuralla.
- Undo: `NOTE_FIELDS`'a `interview_stage_id` eklenir (int, `_token_id` gibi okunur). `changes()` `index`'i sadece `status` ya da `archived` değişince kaydediyor (`application_service.py:441`); koşula `interview_stage_id` eklenir. `undo_change` geri yazılan aşamaya `_place` eder; aşama silinmişse `first_stage`'e. Undo'dan sonra iki sütunun pozisyonları test edilir.
- **Sütun anahtarı okuma** tek bir `parse_column(value)` ile: `saved|applied|offer|rejected` ya da `interview-<int>` (1 ≤ id ≤ `MAX_ID`). Bozuk değer 422; kullanıcının olmayan ya da silinmiş aşaması 422 (move) / yok sayılır (`query.more`). "Show more" (`query.more`) durum yerine sütun anahtarı tutar, en fazla sütun sayısı kadar (≤ 12) anahtar.

**Router** (`applications.py`):
- `PATCH /applications/{id}/move`: `status` yerine `column` alır (`interview-<id>` ya da durum).
- `POST /applications/stages`, `POST /applications/stages/{id}/rename`, `POST /applications/stages/order`, `GET /applications/stages/{id}/delete` (onay modalı), `POST /applications/stages/{id}/delete`, `POST /applications/stages/undo`.
- Hepsi CSRF'li (global), `RequiredUser`; yeni aşama endpoint'leri `limiter` 60/dk (`PATCH /move` bugünkü 120/dk'da kalır). Başarıda board bölgesini yeniden ister (mevcut `HX-Trigger` kalıbı); hata 422 + form ya da toast.
- `POST /applications/{id}/status`: `interview-<id>` değerini de kabul eder.

**Arayüz:**
- `_board.html`: 5 sabit sütunluk grid yerine yatay flex. Interview grubunun üstünde "Interview · n stages" etiketi var; diğer grupların üstünde aynı yükseklikte boşluk.
- Aşama başlığında `⋯` (`icon("more")`, tooltip) ve sürükleme. Sabit sütunlarda ikisi de yok.
- **+** sütunu: `icon("plus")`, `data-tooltip`.
- `app.js`: aşama sıralaması için SortableJS (`direction: horizontal`, `handle: [data-stage-handle]`, sadece Interview grubunda, kartlarla ayrı `group`). SortableJS bırakma yerini imleç konumundan zaten hesaplar; prototipteki "ilk bırakış sayılmıyor" sorunu yaşanmaz. Kenarda kaydırma SortableJS `scroll` seçeneğiyle. Bırakınca `POST /applications/stages/order`.
- Modallar: mevcut `components/forms.html` ve dialog kalıbı. Cancel `type="button"`.

**MCP:** `get_application` / `list_applications` çıktısına `interview_stage` (ad) eklenir. Durum değiştiren araçlar 7. maddedeki kuralı `move()` üzerinden alır. Aşama yöneten MCP aracı yok (kapsam dışı).

### Testler
- Migration (`tests/test_migrations.py`, 0015/0025 kalıbı): `test_0028_interview_stages` 0027'de bir kullanıcı ve iki interview başvurusu (biri arşivli) ekler, upgrade eder, aşamayı ve bağlantıları kontrol eder, downgrade eder. Head kontrolü 0027 → 0028.
- Servis: oluştur / ad kuralları (boş, 31 karakter, tekrar, "İstanbul" ve "istanbul"), 8 sınırı, reorder geçersiz liste, son aşama silinemez, silme kartları taşır, Undo geri getirir ve sınırı kontrol eder.
- `move`: aşamalar arası taşıma durum olayı yazmıyor ve kilitlemiyor, `stage_changed` yazıyor; Applied → aşama bırakma durum olayı ve kilit; Interview → Offer `interview_stage_id`'yi boşaltıyor; Undo aşamayı geri yazıyor; silinmiş aşamaya Undo ilk aşamaya düşüyor.
- Yetki (test-writer): oturumsuz → login; başka kullanıcının aşaması → 404 (rename, delete), 422 (move hedefi, order listesi; hiçbir şey değişmez); bozuk sütun anahtarı → 422; CSRF yok → 403.
- Silme: arşivli kart da taşınıyor; Undo ad çakışmasında ve 8 sınırında reddediyor; eski soft-deleted aşamalar temizleniyor.
- Board HTML: aşamalar sırayla, sabit sütunlarda `⋯` yok, son aşamada Delete devre dışı.

---

## C · Learning takvimi (issue: "Calendar view in the Learning plan")

### Kabul kriterleri
1. Plan kartının başlığında List / Calendar ikon düğmesi var (tooltip'li). List bugünkü sekmeler, Calendar Week / Month görünümü. Seçim hatırlanır (cookie), Week/Month seçimi de.
2. Kontroller: hedef seçici (mevcut `goal` parametresi), ‹ › (ay ya da hafta), Today, "Job steps" çipi, Week / Month.
3. **Month:** pazartesiyle başlayan ızgara. Günde en fazla 3 öğe + "+n more"; telefonda renkli noktalar. Bugün dolu daire, seçili gün çerçeveli.
4. **Week:** 7 gün sütunu; bugünün başlığı mor ve "Today" yazılı. Çerçeve sadece seçili günde (manuel test: iki çerçeve karışıyordu).
5. Bir güne ya da öğeye tıklayınca o gün seçilir. Altta o günün görevleri **mevcut görev satırıyla** listelenir (tamamlandı kutusu, Edit, Reschedule, Delete; toast + Undo bugünkü gibi).
6. Görevler hedefin renginde (Goals kartındaki renk). Biten görevler üstü çizili ve soluk. Gecikmiş açık görevin tarihi kırmızı.
7. **Job steps** (varsayılan açık, cookie): arşivli olmayan her başvurunun `next_step_service.next_step()` sonucu, tarihi varsa o günde gösterilir. Interview'lar saatiyle (00:00 "tüm gün" ise saatsiz), Next step'ler kendi adıyla ("Follow up · Booking.com"). Kesikli ve gri görünür, ikon: Interview çanta, diğerleri bayrak. Tıklayınca başvuruya gider, sürüklenmez.
8. Açık bir görev başka güne sürüklenince `POST /learning/tasks/{id}/reschedule` çağrılır; toast "Moved to Fri, 4 Dec." + Undo. Biten görev sürüklenmez. Klavye ve telefon için yol, görev menüsündeki Reschedule.
9. Arşivli hedeflerin ve silinmiş görevlerin görevleri görünmez (`live_tasks_query`, D-200/D-201).
10. Tarih sınırları: `?date=` geçersizse ya da 2000–2100 dışındaysa bugün.

### Tasarım (D-219)
- `GET /learning`: `view` parametresine `calendar` eklenir; yeni parametreler `cal=month|week`, `date=YYYY-MM-DD` (gösterilen ay/haftanın içindeki seçili gün), `steps=0|1`.
  - Parametre gelince ilgili cookie yazılır: `learning_plan` (list/calendar), `learning_calendar`, `learning_steps`.
  - Parametre yoksa cookie okunur; cookie de yoksa bugünkü varsayılanlar geçerli.
  - Cookie'yi sunucu yazar, JS gerekmez. Sadece izinli değerler yazılır (`list|calendar`, `week|month`, `on|off`), D-216'daki özelliklerle: `Path=/; Max-Age=1 yıl; SameSite=Lax`. Okurken sadece tam bu değerler kabul edilir, diğerleri varsayılan.
- `learning_service.calendar(tasks, start, end)`: `due_date`'e göre gruplanmış görevler. Bütün görevler zaten bir kez okunuyor (≤ 1.000), ek sorgu yok.
- `application_service.steps_between(session, user, start, end, now)`: sorgu burada (`next_step_service` veritabanına dokunmuyor, öyle kalır); `needs_attention` sorgusunu (`application_service.py:1332`) yeniden kullanır ve her başvuru için `next_step()` çağırır. Başvuru başına tek bir Next step (Interview de bir Next step tipi; çift gösterim olmaz). Tarihsiz adımlar (`at=None`: tarihi verilmemiş interview, Offer cevabı) gösterilmez. Erteleme (snooze) sadece Needs attention'ı etkiler, takvimde adım yine görünür. Kullanıcının saat diliminde gün. `user_id` ile filtreli, arşivliler hariç.
- Şablonlar: `learning/_calendar.html` (month/week + gün paneli), `_region.html`'de `view == "calendar"` dalı. Gün paneli mevcut görev satırı macro'sunu kullanır.
- Sürükleme: SortableJS, her gün hücresi bir liste (`group: {name: "calendar", pull: true, put: true}`, `sort: false`, `filter` done ve job steps). `onAdd` → reschedule isteği, sonra bölge yenilenir.
- SPEC'te "Learning için takvim görünümü → V2" satırı güncellenir: Plan kartında takvim MVP'de, Google Calendar senkronu V2'de kalır.

### Testler
- `calendar()` gruplama; `steps_between` (saatli / tüm gün interview, arşivli hariç, başka kullanıcı yok, aralık dışı yok).
- `/learning?view=calendar&cal=week&date=…` doğru haftayı çiziyor, cookie yazıyor; cookie ile parametresiz istek takvimi açıyor; geçersiz tarih → bugün; hedef filtresi takvimi daraltıyor; `steps=0` job steps'i gizliyor.
- Reschedule bugünkü testleri geçerli; Undo: geri alıyor, görev o arada değiştiyse (başka tarih, bitti, silindi) geri almıyor; başka kullanıcının görevi 404.
- Cookie: izinsiz değer yazılmıyor ve okunmuyor; parametresiz istekte cookie'deki görünüm geliyor.

---

## Kararlar (DECISIONS'a)
- **D-217 · Rejected seçimi cookie'de** (A).
- **D-218 · Interview aşamaları** (B): sadece Interview'da, 1–8 aşama, durum kuralları değişmez, soft delete + Undo, rename ve reorder Undo'suz.
- **D-219 · Learning takvimi Plan kartında** (C): ayrı sayfa yok; job steps bağlam için; sürükleyerek reschedule; tercihler cookie'de.

## SPEC değişiklikleri (her biri kendi PR'ında)
- §6.7 Kanban: "Rejected varsayılan daraltılmış; kullanıcının seçimi hatırlanır" (A). Sütunlar: "Interview bir ya da daha fazla aşamadan oluşur…" + liste ve detay durum seçicisi (B).
- §5 veri modeli: `InterviewStage` tablosu, `Application.interview_stage_id` (B).
- §6.10 Plan kartı: List / Calendar (C). Kapsam dışı listesi (satır 117) ve §11 V2 listesi (C).
- §12'ye UX1 maddeleri (A, B, C), CLAUDE.md milestone listesi.

## Adımlar (her adım çalışır, ilgili testler yeşil; her commit öncesi Fatih'e sorulur)
**A** (tek commit, branch `feat/remember-rejected`):
- `feat: remember the Rejected column toggle` — cookie + şablon + app.js + test + D-217 + SPEC.

**B** (branch `feat/interview-stages`):
1. `feat: interview stage model and migration` — model, migration 0028 + testi, `stage_service`, varsayılan aşama (kayıt, seed, fixture'lar), servis testleri.
2. `refactor: board columns keyed by status and stage` — `column_of` çağıranlarının hepsi, `move` / `create` / Undo aşamalı; mevcut board testleri yeşil.
3. `feat: interview stages on the board` — board şablonu, `parse_column`, move endpoint, app.js (kart sürükleme `column` ile).
4. `feat: add, rename, reorder and delete interview stages` — aşama endpoint'leri, modallar, aşama sürükleme, yetki testleri (test-writer).
5. `feat: stage names in list, detail picker and MCP` — liste, detay durum seçicisi, MCP, export.
6. `docs: interview stages in SPEC and decisions` — D-218 + SPEC; security-reviewer.

**C** (branch `feat/learning-calendar`):
1. `feat: calendar data for learning tasks and job steps` — `calendar()` + `steps_between` + testler.
2. `feat: calendar view in the Learning plan` — router parametreleri, cookie'ler, şablonlar (Month, Week, gün paneli).
3. `feat: drag to reschedule with undo` — sürükleyerek reschedule + Undo (menüdeki Reschedule da) + testler.
4. `docs: learning calendar in SPEC and decisions` — D-219 + SPEC; security-reviewer (yeni parametreler, cookie'ler, reschedule).

**Her PR:** `Closes #<issue>`, CLAUDE.md milestone listesinde işaret, manuel test listesi (Chrome + localhost), `LEARNING_LOG.md`'ye 3–5 madde, tam suite + ruff yeşil.

## Riskler
- **B kapsamı en büyük iş:** sütun anahtarı değişikliği board, liste, Undo ve "Show more"a dokunuyor. Adım 2 tek başına çalışır ve test edilir halde bırakılacak.
- **Personal instance migration'ı:** 0028 gerçek veride çalışacak. Önce `scripts/backup_personal.sh`, sonra test kopyasında deneme.
- **SortableJS iki seviye** (aşama ve kart): `handle` ve ayrı `group` ile çakışma önlenir; elle test listesinde özellikle var.
- **Takvimde çok görev olan gün:** Month'ta 3 + "+n more", gün panelinde tam liste.

## Fatih'in cevapları (2026-12-03)
1. Kart başka bir Interview aşamasına sürüklenince Interview modalı (yeni turun tarihi) açılır, atlanabilir. **Evet.**
2. Sütun altında **+ Add job** olmayacak; üstteki Add job düğmesi yeterli (önce "evet" denmişti, plan-reviewer'ın kural sorusundan sonra kaldırıldı).
3. Reschedule'a (menü ve sürükleme) Undo eklenir. **Evet.**
