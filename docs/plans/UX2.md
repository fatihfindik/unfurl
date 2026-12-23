# UX2 — Kart hızlı bakış paneli ve başvuru silme · Teknik plan (Design fazı)

## Context
Fatih'in UX istekleri (2026-12-23). Prototip üzerinden denendi ve onaylandı:
https://claude.ai/artifact/CTX3SYj2XTfj6k8bVcqB7U

1. Board'da karta tıklayınca detay sayfası açılmadan önemli bilgiler görünsün: sağdan açılan bir **hızlı bakış paneli** (quick view).
2. Başvuru **silinebilsin**. Bugün SPEC "Silinmez" diyor (§5.5 `archived`, D-215 "Silme yine yok"). Fatih yanlışlıkla eklenen, iki kez kaydedilen ya da ilgisiz ilanları arşivde tutmak istemiyor.

İki iş ayrı issue, ayrı branch ve ayrı PR olur. Sıra: **A → B**. A paneli arşivle birlikte getirir, **silme düğmesi olmadan**; B silmeyi karta, listeye, panele ve detay sayfasına ekler.

### Fatih'in prototipte ve planda verdiği kararlar (2026-12-23)
- Kartın boş bir yerine tıklamak paneli açar; **şirket adı** bugünkü gibi detay sayfasına gider.
- Panel açıkken başka bir karta tıklamak paneli o karta geçirir; ↑ ↓ aynı sütunda önceki/sonraki karta geçer.
- Panelde: durum etiketi, şirket, pozisyon, yer · çalışma şekli, maaş metni, ilan linki; Next step; varsa Interview; Documents (CV ve mektup, sent/draft); Notes; son 3 timeline olayı; altta "Open full page", arşiv ve (B'de) silme.
- Panel board'un üstünde sağda durur; board daralmaz, arka plan kararmaz, board kullanılabilir kalır.
- **Silme kartta (arşivin sağında), liste satırında, panelde ve detay sayfasında.** Fatih bunu Claude'un "sadece panelde" önerisine karşı seçti. Karttaki çöp kutusu normalde gri, üstüne gelince kırmızı; iki ikon arasında boşluk.
- Silme onay penceresi açmaz: diğer silmeler gibi **toast + Undo**. Toast: "Deleted {Company}."

---

## A · Kart hızlı bakış paneli (issue #159: "Quick view panel on the board")

### Kabul kriterleri
1. Kartın boş bir yerine tıklamak (sürüklemeden) sağda paneli açar; board yerinde kalır, kaydırılabilir ve kartlar sürüklenebilir. Şirket adı linki ve arşiv ikonu paneli açmaz.
2. Klavye ve ekran okuyucu: kartta pozisyon adı bir düğmedir ("Quick view {Company}", `aria-haspopup="dialog"`); Enter/Space paneli açar.
3. Panel açıkken başka karta tıklamak paneli o karta geçirir; seçili kart çerçeveyle belli olur.
4. Panelde ↑ ↓ (tooltip'li ikon) aynı sütunun **ekrandaki** önceki/sonraki kartına geçer ("Show archived" açıksa arşivliler dahil); sütunun ucunda başa/sona sarar.
5. ✕ ve Esc paneli kapatır, odak karta döner. Panelden açılan bir modal (ör. Interview modalı) açıkken Esc sadece modalı kapatır. ↗ ve "Open full page" detay sayfasına gider.
6. İçerik: yukarıdaki liste. Boş alanlar gösterilmez (maaş yoksa maaş yok, not yoksa Notes başlığı yok). Belgeler sadece adı, versiyonu ve "Sent"/"Draft" durumu: önizleme yok.
7. Next step "Done" bugünkü `POST /applications/{id}/next-step/done` ile çalışır; panel ve board yenilenir.
8. Panelden arşivleme: kart board'dan kalkar, toast + Undo (bugünkü istek), panel sütundaki bir sonraki karta geçer, yoksa kapanır.
9. Panel ekranın sağında sabit durur; içerik uzunsa sadece ortası kayar, başlık ve alt düğmeler hep görünür. Telefonda tam genişlik.
10. Board yeniden yüklendiğinde (sürükleme, Undo, filtre) açık panel aynı kartı gösterir; kart artık board'da yoksa kapanır.
11. Başka kullanıcının başvurusu 404; oturumsuz login'e yönlenir.

### Tasarım (D-225)
- **Endpoint:** `GET /applications/{id}/peek` → `applications/_peek.html`. `RequiredUser`, `get_owned_application` (404), `limiter` 120/dk (karttan karta hızlı geçiş). Sadece okur.
- **Veri:** yeni servis fonksiyonu yok. Router'daki mevcut `next_step_context`, `details_context`, `documents_context` ve `timeline_context` (son 3 olay) kullanılır; `detail_context`'in tamamı değil (`neighbours` ve `status_picker` gereksiz sorgu).
- **Kabuk:** `components/drawer.html` makrosu genişletilir: başlık için `title` yerine isteğe bağlı bir başlık bloğu ve sabit **footer** alanı (bugün sabit başlık var, footer yok); `modal=False` seçeneği `backdrop` sınıfını kaldırır. Belge drawer'ı (D-166) değişmeden çalışır (test).
- **Non-modal:** `dialog.show()`; D-010'daki "modal ve drawer `showModal()`" kuralının istisnası olarak D-225'e yazılır (gerekçe: board kullanılabilir kalmalı). Non-modal `<dialog>` Esc'i kendisi kapatmaz: `app.js` Esc'i sadece panel açıkken ve **açık bir modal dialog yokken** işler (kriter 5).
- **Tıklama ve sürükleme ayrımı:** `[data-board-list]` üzerinde tek `click` dinleyicisi. Hedef `a`, `button` ya da `[data-archived]` içindeyse bir şey yapmaz. Sortable sürüklemesi `onStart`'ta `dragging = true`, `onEnd`'de `setTimeout(() => dragging = false, 0)`; Chrome native drag'den sonra click atmadığı için bayrak bir sonraki gerçek tıklamayı yutmaz. Ayrıca `pointerdown` ile `click` arasındaki mesafe > 5 px ise tıklama sayılmaz.
- **Kart erişilebilirliği:** `<article>` olduğu gibi kalır (`tabindex` yok). Pozisyon satırı `<span>` yerine `<button type="button" data-peek="{id}" aria-haspopup="dialog">` olur, görünümü aynı; gizli metin "Quick view {Company}". Fare tıklaması kartın herhangi boş yerinde de aynı düğmenin işini yapar.
- **Seçili kart:** `data-peek-open` attribute'u; board yeniden çizilince (`htmx:afterSettle`) JS seçili id'yi tekrar işaretler, kart yoksa paneli kapatır (kriter 10).
- **↑ ↓:** sıradaki kart sunucudan değil ekrandaki DOM'dan bulunur (filtreler ve "Show more" ile görünen sıra), sonra aynı `peek` isteği.
- **Yenileme:** panel `hx-trigger="applications-changed from:body, application-changed from:body"` ile kendini yeniden ister (next-step/done'ın NoNextStep dalı sadece `application-changed` gönderiyor).

### Testler
- `GET /applications/{id}/peek`: sahibine 200 ve şirket, pozisyon, next step, belge adları, en fazla 3 olay; boş maaş ve boş not başlığı yok; başka kullanıcı 404; oturumsuz login; bozuk id 404.
- Board HTML: pozisyon düğmesi `aria-haspopup="dialog"` ve gizli "Quick view {Company}"; `#peek` dialog'u sayfada bir kez ve `backdrop` sınıfı yok.
- Belge drawer'ı (D-166) makro değişikliğinden sonra aynı çiziliyor (mevcut testler yeşil).
- JS davranışı (tıklama/sürükleme ayrımı, ↑ ↓, Esc, odak) Chrome'da elle; kabul listesi PR'da. Not: pozisyon satırı artık düğme olduğu için (Sortable `filter: "button"`) sürükleme o satırdan başlamaz; kartın diğer yerlerinden başlar (elle test).

---

## B · Başvuru silme (issue #160: "Delete an application")

### Kabul kriterleri
1. Kartta arşiv (arşivli kartta Restore) ikonunun sağında çöp kutusu (tooltip "Delete", gizli metin "Delete {Company}"); normalde gri, hover'da kırmızı. Liste satırında, panelde ve detay sayfasının başlığında (durum seçicinin yanında) aynı ikon.
2. Silme onay sormaz: başvuru hemen her yerden kalkar, toast "Deleted {Company}." + **Undo**. Detay sayfasından silinince board'a dönülür ve toast orada görünür.
3. Undo süresi içinde Undo başvuruyu her şeyiyle aynen geri getirir: aynı sütun ve sıra (arşivliyse arşivli ve sırasız), belgeler, timeline, Interview prep, hikâye bağları, uyum analizleri, incelemeler, provalar, bildirimler.
4. Süre dolunca başvuru ve ona bağlı her şey kalıcı silinir. Temizlik hem her girişli istekte (`purge_if_due`) hem de dakikada bir zamanlayıcıyla çalışır; yani en geç `KEEP` + 1 dk sonra. Undo bundan sonra gelirse "Nothing to undo." (404 değil).
5. Bu başvuru için yapılan CV, mektup ve Canva kopyaları **silinmez**: Documents'ta kalır, başvuru bağları boşalır (bugünkü `SET NULL`). Kilitli kopyalar kilitli kalır. **Açık soru 1 ve 2.**
6. Silinmiş başvuru Undo süresi içinde de hiçbir **görünen** yerde yoktur (aşağıdaki A listesi). Geri getirme ve bütünlük yolları onu görmeye devam eder (B listesi), böylece Undo hiçbir bağı kaybetmez.
7. Hiçbir MCP aracı başvuru silmez (asistan kuralı değişmez).
8. Başka kullanıcının başvurusu 404 ve hiçbir şey değişmez; CSRF yoksa 403; Undo token'ı başka kullanıcıda ya da başka türde işlemez.

### Tasarım (D-226)
**Neden `DeletedItem` değil:** `trash_service` satırın JSON kopyasını saklar ve Undo'da **yeni id'li** bir satır kurar. Başvuruya 10'dan fazla tablo bağlı (CASCADE: `ApplicationEvent`, `ApplicationDocument`, `AIResult` iki tablo, prep soruları, hikâye bağları, provalar, bildirimler; SET NULL: CV, mektup ve Canva kopyaları, Learning hedefi kaynağı). Hepsini yeni id'lerle bağlarıyla yeniden kurmak hataya açık. Bunun yerine Interview aşamalarındaki (D-218) ve MCP görev silmedeki (D-200) gibi **soft delete + kısa süre sonra kalıcı silme**.

**Model:** `Application.deleted_at: datetime | None` (`datetime_column(nullable=True)`, index). **Migration 0029** sadece kolonu ekler (SQLite için `batch_alter_table`).

**Görünmezlik:** `application_service.live(query)` yardımcı fonksiyonu `Application.deleted_at.is_(None)` ekler. Adım B1'in ilk işi `grep -rn -E "select\(Application|select_from\(Application|session\.get\(Application|join\(Application" app` listesini üç gruba ayırıp her yere ya `live()` ya da nedenini söyleyen bir yorum yazmak. Liste PR açıklamasına da girer.

*A · Görünen yerler (`live()` ya da silinmişi "yok" say):*
- `get_owned_application` → silinmişe 404; id ile gelen bütün sayfalar ve istekler (detay, `peek`, drawer, next step, notlar, prep, provalar…) kendiliğinden kapanır.
- Board, liste, sayılar ve "Show archived (n)" (`select_from(Application)` sayımları dahil: `application_service.py` ~340, ~1684), `neighbours` (arşivli dalı dahil), Needs attention.
- `find_by_url` ve `find_same_job`: eklenti `/jobs/check` ve MCP `add_application` silinmiş başvuruyu "Already saved" diye göstermez; aynı ilan yeniden eklenebilir.
- Belge sayfalarındaki gruplar ve "← {Başvuru}" linkleri: `routers/cvs.py` ~225–252, `routers/cover_letters.py` ~278, `routers/canva.py` ~70–80; `document_service` ve `cover_letter_service`'teki "used by" (yalnızca gösterim için olanlar).
- Canva: `canva_service.applications_to_pick` ve `owned_application` (yeni kopya silinmiş başvuruya bağlanamaz).
- `review_service`, `practice_service`, `fit_service` içindeki `session.get(Application, …)`: silinmişse "yok".
- Bildirimler: üretim (`notification_service` ~90), ayrıca zildeki liste ve okunmamış sayısı (`latest`, `unread_count`, ~457–473) silinmiş başvurunun bildirimlerini göstermez.
- MCP: `list_applications`, `get_application`, `_jobs_of` (~970).

*B · Bütünlük ve geri getirme (filtre yok, yorumla):*
- `document_service.py` ~390, ~412, ~423 (`delete_cv` / `restore_cv` bağları), `cover_letter_service` aynı yerler, `canva_service.py` ~356.
- `application_service.py` ~841 (`_undo_link`), ~1217 (`job_using_canva`: `canva_*_id` unique index'ini korur).
- `profile_service.py` ~248 (hikâye geri getirme), `learning_service.py` ~762 (hedef geri getirme), `interview_prep_service.py` ~509.
- `move_all_day_times` (~1757): silinmiş başvurunun saatleri de kayar, Undo'dan sonra doğru olsun.
- `stage_service` (~184) aşama silerken kartları taşır: silinmiş kartı da taşır, yoksa Undo onu silinmiş aşamaya geri koyardı.
- Unique kısıtlar (`cover_letter_id`, `canva_cv_id`, `canva_letter_id`): silinmiş başvuru bağlı belgeyi tutmaya devam eder; Undo süresinde o belge başka başvuruya bağlanamaz. `link_cv` IntegrityError'ı yakalıyor (~1092); mektup ve Canva bağlama yolları da aynı normal mesajı vermeli, 500 değil (test).

*C · Sınırlar:* `MAX_APPLICATIONS_PER_USER` (`application_service.py` ~339) silinmiş başvuruları **kalıcı silinene kadar sayar** (en fazla birkaç dakika). Böylece Undo sınırı yeniden kontrol etmek zorunda kalmaz (test).
- `stage_service` sayımları ve `_renumber_cards`: silinmiş kartı taşır ama ona pozisyon vermez ve aşama silme onayındaki sayıya katmaz.

**Servis** `application_service.delete(session, user, application)`:
- `deleted_at = now`, sütunu yeniden numaralar (D-063; `column_of` sadece canlıları sayar), timeline'a olay **yazmaz**.
- Undo token'ı: imzalı (mevcut `undo_service` kalıbı, tür `"application_delete"`): başvuru id'si, `index` (arşivliyse yok) ve `deleted_at`. Undo: `UPDATE application SET deleted_at = NULL WHERE id = :id AND user_id = :u AND deleted_at = :t`; `:t` token'daki metinden okunur ve kolonla aynı tip (`datetime_column`, `as_utc`) üzerinden bağlanır, yoksa SQLite (naive) ile Postgres (aware) arasında eşleşmez; Undo testi Postgres CI'da da koşar. Satır sayısı 1 ise `_place(..., index)` (arşivliyse yer değişmez), değilse "Nothing to undo." Böylece iki Undo aynı anda gelirse sadece biri işler, kalıcı silinmişse de "Nothing to undo".
- Aşaması o arada silinmişse `first_stage`'e (D-218 Undo kuralı).
- Silinmiş başvuruya ait eski Undo token'ları (move, archive, add): `get_owned_application` 404 verdiği için "Nothing to undo." döner (test).

**Kalıcı silme:** `trash_service.purge_old` önce id'leri seçer (`select(Application.id).where(deleted_at < cutoff)`; tarih karşılaştırması SQL'de, yüklü satır yok), sonra `delete(Application).where(Application.id.in_(ids)).execution_options(synchronize_session=False)`. Veritabanının `ondelete` kuralları gerisini yapar (SQLite'ta `PRAGMA foreign_keys=ON` açık, `db.py`; her çocuk FK'de `ondelete` var). `purge_old` `remember()`/`take()` içinde de çağrıldığı için session'da yüklü bir başvuru varken de çalıştığı test edilir; cascade testi Postgres CI'da da koşar.
- **Gönderilen PDF'ler:** Canva kopyasıyla birlikte kalır (açık soru 2). Kopya kilitli olduğu için PDF'ine dokunmak kilit kuralını bozardı (D-082, D-208 "kilitten sonra PDF değişmez").
- **Zamanlayıcı:** `app/scheduler.py`'ye dakikada bir `purge_deleted` işi (`trash_service.purge_old` + commit), `purge_notifications` kalıbıyla.

**Router** (`applications.py`):
- `POST /applications/{id}/delete` → 204 + `HX-Trigger` toast ve Undo (arşivle aynı kalıp). Detay sayfasından (`from=detail` alanı) `HX-Redirect: /` ve toast flash ile board'da.
- `POST /applications/delete/undo` (token). İkisi de CSRF'li (global), `RequiredUser`, `limiter` 60/dk.

**Export ve hesap silme:** export silinmiş başvuruyu `deleted_at` ile birlikte yazar (D-200'deki görevler gibi; çocuk satırları da export'ta olduğu için tutarlı). Açık soru 3. Hesap silme değişmez.

**Arayüz:**
- `_card.html` alt satırı: arşiv (ya da restore) + çöp kutusu (`icon("trash")`, mevcut), `hover:text-red-text hover:bg-red-bg`. SortableJS `filter: "[data-archived], button"` düğmeleri zaten kapsıyor.
- `_list.html` satırı, detay başlığı ve panel footer'ı: aynı ikon.

### SPEC ve DECISIONS değişiklikleri (B'nin PR'ında)
- §5.5 `archived` satırı: "Silinmez." yerine "Kalıcı silmek için Delete (UX2-B)". Yeni satır: `deleted_at`.
- §6.7 Kart maddesi: arşiv **ve silme** ikonu; liste ve detay başlığında silme.
- §10.2 Veri minimizasyonu ve **D-208**: "başvuru silinince PDF silinir" yerine "başvuru silinince PDF Canva kopyasıyla kalır; kopya kaydı ya da hesap silinince silinir".
- §6.0/2: toast + Undo kullanan işlemler listesine başvuru silme.
- §10.2 Veri dışa aktarma: silinmiş başvuru `deleted_at` ile.
- D-215: "Silme yine yok" cümlesinin yanına "(UX2-B, D-226 ile değişti)".
- §12: UX2-B maddesi. Başlıkta v2.3.1 notu.
- A'nın PR'ında: §6.7'ye hızlı bakış paneli maddesi, §12'ye UX2 bölümü ve UX2-A, başlıkta v2.3.0, D-225.

### Testler
- Migration: `test_0029_application_deleted_at` (kolon ekleniyor, downgrade kaldırıyor); head kontrolü 0028 → 0029.
- Servis: silme sütunu yeniden numaralıyor; Undo aynı yere koyuyor; arşivli kart silinip Undo ile geri gelince arşivli ve sırasız; ikinci Undo "Nothing to undo"; aşaması silinmişse ilk aşamaya; silinmiş başvurunun eski move/archive/add Undo token'ları "Nothing to undo".
- Kalıcı silme: `KEEP` geçmiş `deleted_at` → `purge_old` başvuruyu siliyor; olaylar, prep, provalar, bildirimler gidiyor; CV kopyası kalıyor ve `application_id`'si boş; session'da yüklü başvuru varken de çalışıyor; purge'den sonra gelen Undo "Nothing to undo" (404 değil); zamanlayıcı işi kayıtlı.
- **Bütünlük:** CV'yi sil, başvurusunu sil, ikisini de geri al → bağ geri geliyor. Hikâyesi olan başvuru silinip geri gelince bağ duruyor.
- **Görünmezlik (tek test, çok yer):** silinmiş başvuru board, liste, sayılar, Show archived sayısı, detay (404), `peek` (404), Needs attention, zil listesi ve okunmamış sayısı, Job steps, `/jobs/check`, MCP `list_applications` / `get_application` / `add_application` (aynı link yeniden eklenebiliyor), Documents "used by" ve Canva seçicisinde yok.
- Arayüz: karttan, listeden ve detaydan silme (detayda `HX-Redirect` + flash).
- Sınır: silinmiş başvuru kalıcı silinene kadar `MAX_APPLICATIONS_PER_USER`'a sayılıyor.
- Unique: Undo süresinde silinmiş başvurunun mektubunu ya da Canva kopyasını başka başvuruya bağlamak normal hata mesajı veriyor, 500 değil.
- Yetki (test-writer): oturumsuz login; başka kullanıcının başvurusu 404 ve hiçbir şey değişmiyor; CSRF yok 403; başka türün ya da başka kullanıcının token'ı işlemiyor.
- MCP: hiçbir araç `deleted_at` yazmıyor (mevcut "MCP satır silmez" testine eklenir).
- Export: silinmiş başvuru `deleted_at` ile; export hariç listesi testi yeşil (D-130).

---

## Kararlar (DECISIONS'a)
- **D-225 · Hızlı bakış paneli** (A): `GET /applications/{id}/peek`, non-modal drawer (D-010 istisnası), pozisyon düğmesi + boş alana tıklama, ↑ ↓ ekrandaki sıraya göre.
- **D-226 · Başvuru silme** (B): soft delete + Undo + kalıcı silme (`purge_old` + zamanlayıcı); görünen yerler `live()`, bütünlük yolları filtresiz; belge kopyaları kalır; D-215'teki "silme yok" kararını değiştirir.

## Adımlar (her adım çalışır, ilgili testler yeşil; her commit öncesi Fatih'e diff gösterilir ve sorulur)
**A** (branch `ux2-a-quick-view`):
1. `docs: plan UX2 quick view and application delete` — bu plan, SPEC §6.7 ve §12 (UX2-A), D-225; CLAUDE.md milestone listesine UX2-A ve UX2-B satırları ve "Next:"; issue'lar açılır.
2. `feat: quick view endpoint and panel template` — `GET /peek`, `_peek.html`, drawer makrosu (başlık bloğu, footer, `modal=False`), testler.
3. `feat: open the quick view from board cards` — pozisyon düğmesi, `app.js` (tıklama/sürükleme ayrımı, seçili kart, ↑ ↓, Esc, odak, yenileme), panelden arşiv ve Done.
4. Manuel test (Chrome + localhost), security-reviewer, PR: `Closes #<A>`, CLAUDE.md'de UX2-A işareti, `LEARNING_LOG.md`.

**B** (branch `ux2-b-delete-application`, A merge edildikten sonra):
1. `feat: soft delete column for applications` — model, migration 0029 + testi, `live()`, A/B/C listesi uygulanır, görünmezlik ve bütünlük testleri.
2. `feat: delete and undo for applications` — servis, purge (`purge_old` + zamanlayıcı), PDF kuralı, router, servis ve purge testleri.
3. `feat: delete buttons on card, list, quick view and detail` — şablonlar, detaydan redirect + flash, arayüz testleri; yetki testleri (test-writer).
4. `docs: application delete in SPEC and decisions` — SPEC (§5.5, §6.7, §10.2, §12), D-208 güncellemesi, D-215 notu, D-226.
5. Manuel test, security-reviewer, PR: `Closes #<B>`, CLAUDE.md'de UX2-B, `LEARNING_LOG.md`. Personal instance'a almadan önce `scripts/backup_personal.sh` (migration 0029).

**Her PR:** tam suite + ruff yeşil, manuel test listesi (kısa, sıralı, yap → bekle), claude.ai SPEC kopyası yenilenir (SPEC değişen commit'ten sonra).

## Riskler
- `live()` unutulan bir görünen sorgu silinmiş başvuruyu Undo süresinde gösterebilir. Etki kısa (≤ ~3 dk); grep listesi ve görünmezlik testi en çok kullanılan yerleri kapsar.
- Bütünlük yollarına yanlışlıkla `live()` eklemek Undo'da bağ kaybettirir; bütünlük testi bunu yakalar.
- Non-modal `<dialog>` odak yönetimi: `show()` odağı taşımaz; açılınca panelin başlığına odak verilir, kapanınca odak kartın düğmesine döner.
- Personal instance migration'ı: 0029 sadece nullable bir kolon ekler; yine de önce yedek.

## Açık sorular (Fatih)
1. **Kilitli belgeler:** silinen başvurunun gönderilmiş (kilitli) CV ya da mektup kopyası Documents'ta kalır. Kilitli belge bugün hiç silinemiyor (D-082), yani bu kopya sonsuza kadar kalır. Önerilen: **kalsın** (ne gönderdiğinin kaydı; arşivli başvurularda da bugün böyle). Alternatif: kalıcı silmede başvuruya bağlı kilitli kopyalar da silinir.
2. **Gönderilen PDF'ler (Canva kopyaları, D-208):** SPEC §10.2 ve D-208 "başvuru silinince PDF silinir" diyor. Ama gönderilmiş Canva kopyası kilitli; PDF'ini silmek kilitli bir satırı değiştirmek (`pdf_path` boşalır) ve kilit kuralına ikinci bir istisna demek (plan-reviewer, 2. tur). Önerilen: **PDF kopyayla kalır**, SPEC §10.2 ve D-208'deki cümle düzeltilir (1. soruyla tutarlı: gönderilenin kaydı kalır). Alternatif: kalıcı silmede PDF silinir, D-226 ve CLAUDE.md'ye kilit istisnası yazılır.
3. **Export:** silinmiş başvuru Undo süresinde export alınırsa `deleted_at` ile yazılsın (önerilen, D-200 gibi) mı, hiç yazılmasın mı?

## Fatih'in cevapları (2026-12-23)
1. Silinen başvurunun kilitli CV ve mektup kopyaları Documents'ta kalır. **Evet** (önerilen).
2. Gönderilen Canva PDF'leri kopyayla kalır; kilitli satıra dokunulmaz, SPEC §10.2 ve D-208 düzeltilir. **Evet** (önerilen).
3. Export silinmiş başvuruyu `deleted_at` ile yazar. **Evet** (önerilen).
