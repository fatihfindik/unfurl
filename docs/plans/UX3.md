# UX3-A — Takvimde gün içi sıralama · Teknik plan (Design fazı)

## Context
Fatih'in isteği (2026-12-26, ekran görüntüsü + prototip): Learning takvimindeki görevleri bir gün **içinde** sürükleyip sıralamak. Prototip denendi ve onaylandı: https://claude.ai/artifact/JZkhuuSffyauARLCcphjvN

Prototipteki ok butonları (↑ ↓ ← →) Fatih'in kararıyla **yok**: sadece sürükle-bırak. Başka güne taşıma için kartı açıp tarih değiştirmek (menüdeki Reschedule) zaten var.

### Bugün ne var (kodda doğrulandı)
- **Günler arası sürükleme zaten var** (UX1-C, D-219): `initCalendar` (`app.js` ~591), SortableJS (`sortable.min.js`, projede hazır), `sort: false`, `onAdd` → `POST /learning/tasks/{id}/reschedule` + Undo. Gün içinde sıralama kapalı (`sort: false`).
- Takvimde bir günün sırası `calendar_days`'te `(done, id)`: yani eklenme sırası. `sort_order` yok sayılıyor.
- **`LearningTask.sort_order` zaten var** (int, varsayılan 0). Liste sekmeleri, MCP ve bildirimler `(due_date, sort_order, id)` ile sıralıyor (`learning_service.py` ~351, `mcp_server.py` ~246, `notification_service.py` ~203). Sadece M10'un planladığı görevler `sort_order=1,2,3…` alıyor (her biri farklı hafta, yani aynı günde çakışmaz).

Sonuç: **migration yok, yeni bağımlılık yok** (SortableJS SPEC §3 içinde zaten). İş: takvim sırasını `sort_order`'a bağlamak, sürüklemeye sıra bilgisi eklemek, kaydetmek ve Undo.

### Fatih'in kararları
- Sadece sürükle-bırak, ok butonu yok.
- Tamamlanmış görevler sabit: sürüklenmez, günün altında kalır (bugün de öyle: açıklar önce).
- Telefonda kartı kısa basılı tutup sürüklemek (bugünkü `delay: 150`, `delayOnTouchOnly`).

---

## Kabul kriterleri
1. **Week** ve **Month**'ta açık bir görevi aynı gün içinde sürüklemek sırayı değiştirir; sayfa yenilenince, liste sekmelerinde ve günün alt listesinde aynı sıra görünür.
2. Bir görevi başka güne sürüklerken **bırakılan yer** sırayı belirler (bugün hep sona eklenir).
3. Her taşımada toast + **Undo**: aynı gün için "Order saved.", başka gün için "Moved to {gün}." (bugünkü metin). Undo hem günü hem sırayı geri getirir.
4. Tamamlanmış görevler ve Job steps (gri, kesikli) sürüklenmez. Bir günde sıra her zaman: Job steps, açık görevler, biten görevler (bugünkü çizim). Açık bir görev bitenlerin altına ya da Job step'lerin üstüne taşınmaz; Job step'li bir günde de günün ilk açık görevi olarak bırakılabilir.
5. Menüdeki Reschedule ve Edit modalında tarih değişince görev yeni günün **sonuna** gider (bugünkü davranış, artık açıkça).
6. Aynı yere bırakmak (sıra değişmedi) istek göndermez ya da 204 döner, toast yok.
7. Sürükleme sonrası güne tıklama olmaz (bugünkü `calendarDragging` bayrağı korunur).
8. Başka kullanıcının görevi 404 ve hiçbir şey değişmez; oturumsuz login'e yönlenir; CSRF yoksa 403; bozuk `before` toast'ta söylenir, hiçbir şey değişmez.
9. Month'ta da çalışır. "+n more" olan günde gösterilen listenin **sonuna** bırakmak görevi günün sonuna koyar (gizli görevlerin de sonuna); gösterilen bir görevin önüne bırakmak tam o görevin önüne koyar.
10. **Hedef filtresi açıkken** de doğru yere düşer: bırakılan yer, filtrelenmiş (gizli) başka hedeflerin görevlerine göre değil, önüne bırakılan görevin kendisine göre belirlenir.

## Tasarım (D-227)
**Sıra modeli:** bir günün açık görevleri `sort_order` ile `0, 1, 2…` numaralanır; her taşımada **sadece etkilenen günler** (kaynak ve hedef) yeniden numaralanır. Eşitlikte `id` (bugünkü düzen). Tamamlanmışlar sıra dışı: takvimde sonda, `(done, sort_order, id)`.

**Servis** (`learning_service.py`):
- `move_task(session, user, task, due_date, before_id)`: hedef günün **açık, canlı, bu kullanıcının, arşivli olmayan hedefe ait** görevlerini (`live_tasks_query`) `(sort_order, id)` sırasıyla alır, görevi çıkarır ve `before_id` görevinin önüne ekler; `before_id` boşsa, o günde açık değilse ya da başka güne aitse (bayat istek) sona ekler. Günü `0, 1, 2…` yeniden numaralar; tarih değiştiyse kaynak günü de numaralar. Biten, silinmiş (MCP soft delete) ve arşivli hedefin görevlerine dokunmaz. Tek commit.
- **Neden indeks değil "önündeki görev":** takvimde hedef filtresi açıkken sadece o hedefin görevleri çizilir, Job step'ler de açık görevlerden önce gelir; ekrandaki sıra numarası sunucudaki günün sırasıyla uyuşmaz. "Şu görevin önüne" her iki durumda da doğru (plan-reviewer, 1. tur).
- `reschedule()` (menü, Edit, Undo'nun eski yolu) görevi yeni günün sonuna koyar (`before_id` yok). `update_task` tarih değiştirirse aynı.
- **Yeni görev ve geri açılan görev günün sonuna gider:** `add_task` `sort_order` = o günün en büyüğü + 1; bir görev tamamlanmaktan geri açılırsa (varsa) aynı kural. Yoksa yeni görev `sort_order=0` alıp yeniden numaralanmış günde ikinci sıraya düşerdi (plan-reviewer, 3).
- `calendar_days` sıralaması `(done, sort_order, id)`.
- MCP ve change-set yolları (görev ekleme, tarih kaydırma) numarayı yeniden vermez: görev `sort_order` değeriyle bir yere düşer, kullanıcı sürükleyip düzeltir. Kabul edilen sınırlama (sadece görünüm sırası; veri bozulmaz).

**Router:** mevcut `POST /learning/tasks/{id}/reschedule` isteğe bağlı `before` alanı alır (önüne bırakılan görevin id'si; yeni endpoint yok). `before` yoksa sona (menü gibi). Kontrol sırası: sahiplik (404) → görev açık mı (bugünkü 204 + toast) → tarih → `before` (boş ya da pozitif tam sayı, `MAX_ID` altı; bozuksa toast + değişiklik yok) → taşı. Sonuç sıra bugünküyle aynıysa (aynı gün, aynı yer) 204 + `learning-changed`, toast ve Undo yok; aynı gün ama sıra farklıysa taşır, toast "Order saved." Eski sırayı bulmak için de aynı `(sort_order, id)` sıralaması kullanılır. Limit 60/dk (aynı).

**Undo:** mevcut imzalı reschedule token'ı genişler: görevin eski günde **önündeki değil, arkasındaki** görevin id'si (`ob`, sonda 0) ve yeni yerde arkasındaki görevin id'si (`nb`, sonda 0). `read_reschedule_token` artık (görev, eski gün, yeni gün, `ob`, `nb`) döner; `ob` ve `nb` `t` gibi doğrulanır (tam sayı, `0 ≤ x ≤ 2³¹−1`), bozuksa token geçersiz. Undo koşulu: görev canlı, açık, token'daki yeni günde **ve** şu an arkasındaki görev `nb` (yani o günden beri o görevin yeri değişmedi; sonradan yapılan başka bir sıralamanın üstüne yazmaz). O zaman görev eski güne `ob` görevinin önüne taşınır (`ob` artık yoksa ya da başka güne geçtiyse sona). Yeni alanları olmayan eski token'lar (`UNDO_SECONDS` = 60 sn yaşar) eski davranışla sona koyar. Başka kullanıcının ve başka türün token'ı işlemez. Mevcut token testleri yeni dönüş biçimine uyarlanır.

**Arayüz** (`app.js` `initCalendar`, `_calendar.html`):
- `sort: false` kalkar; `onAdd` ve yeni `onUpdate` aynı isteği gönderir: `due_date` + `before` = bırakılan çipten sonra gelen **ilk `[data-draggable]` kardeşin** `data-task` değeri (yoksa `before` gönderilmez = sona). Biten çipler ve Job step'ler `data-draggable` olmadığı için hiç "önüne" seçilmez.
- `onMove`: üzerine gelinen öğe `data-draggable` değilse (biten görev, Job step) yerleştirme reddedilir; Job step'li günde ilk açık görevin önüne bırakmak çalışmalı (manuel testte denenir).
- Sürükleme sonrası bölge `learning-changed` ile sunucudan yeniden çizilir (bugünkü akış); DOM'daki geçici hâl sunucu sırasıyla düzelir.
- Çipte yeni görsel yok; ok butonu yok. İmleç `cursor-grab` zaten var. Alt satırdaki ipucu metni: "Drag a task to another day to move it, or up and down to reorder." (UI metni İngilizce).
- Week sütunları dar: uzun başlıklı çip bugünkü gibi `wrap` (alt alta satır) kalır; çipleri kısaltmak bu işin dışında (Fatih isterse ayrı, küçük bir iş).

**SortableJS ile ilgili:** `forceFallback` ve `delay` aynen kalır (UX1-C manuel testinden: metin üstünde native drag seçime dönüşüyordu).

## Testler
- Servis: `move_task` aynı gün (başa, ortaya, sona), başka güne belirli görevin önüne, `before` yok / başka günde / bitmiş / başkasının görevi ise sona; sadece o iki günün görevleri yeniden numaralanıyor; hedef günde biten, silinmiş (MCP soft delete) ve arşivli hedefin görevleri sayılmıyor ve değişmiyor; başka kullanıcının aynı günlü görevi etkilenmiyor. **Hedef filtresi:** gün başka hedeflerin görevlerini de içerirken filtrelenmiş görünümden gelen `before` doğru yere koyuyor. Job step'li gün (step'ler sırayı etkilemiyor).
- `add_task` günün sonuna gidiyor (yeniden numaralanmış günde de); geri açılan görev (varsa) aynı.
- `calendar_days` ve liste sekmesi aynı sırayı veriyor (`sort_order` değişince ikisi de değişiyor); takvim HTML'inde çip sırası.
- Router: `before` ile istek (aynı gün, başka gün), `before` yok (sona), bozuk `before` (negatif, metin, çok büyük) toast + değişiklik yok, `before` başka kullanıcının görevi (sona konur, o görev etkilenmez), aynı yere bırakma (204, Undo yok), biten görev reddi (bugünkü mesaj), başka kullanıcı 404, oturumsuz login, CSRF 403 (test-writer).
- Undo: sıra ve gün geri geliyor; görev o arada değiştiyse geri almıyor; **sıralamadan sonra yapılan başka bir sıralamanın üstüne yazmıyor**; eski biçimli token sona koyuyor; `ob`/`nb` bozulmuş ya da imzası tutmayan token işlemiyor; başka kullanıcının/türün token'ı işlemiyor; mevcut token testleri yeni dönüş biçimiyle yeşil.
- `reschedule` ve Edit'te tarih değişince görev günün sonunda.
- JS davranışı (gün içi sürükleme, bırakılan yer, biten çipin altına bırakamama, tıklamanın yutulması, telefon) Chrome'da elle; kısa, sıralı liste PR'da.

## SPEC ve DECISIONS (aynı PR'da)
- **§6.10 Learning**, "Plan kartında takvim (UX1-C, D-219)" maddesi: "Açık bir görevi başka güne sürüklemek…" cümlesine gün içinde sıralama, sıranın `sort_order`'da saklanması, bırakılan yerin sırayı belirlemesi, Undo, "klavye ve telefon için menüdeki Reschedule" (sıralamanın klavye karşılığı yok, kasıtlı: Fatih ok butonu istemedi).
- **§5.10 Learning tabloları**, `LearningTask`: `sort_order` = günün içindeki sıra (açık görevler, 0'dan; yeni görev günün sonuna).
- **§12**: UX1 maddelerinin yanına UX3-A; SPEC başlığına yeni sürüm notu (adım 1).
- **D-227 · Takvimde gün içi sıralama:** yukarıdaki sıra modeli, tek endpoint, Undo token'ı, "ok butonu yok" kararı ve gerekçesi (dar kartlar; tek kullanıcı; Reschedule menüsü klavye yolu olarak duruyor).
- CLAUDE.md milestone listesine UX3-A.

## Adımlar (her adım çalışır, ilgili testler yeşil; her commit öncesi Fatih'e diff gösterilir ve sorulur)
Branch `ux3-a-calendar-reorder` (main'den).
1. `docs: plan UX3 calendar reorder` — bu plan, SPEC §6/§5/§12, D-227, CLAUDE.md satırı; issue açılır.
2. `feat: order tasks inside a day` — `move_task`, `calendar_days` sırası, `reschedule`/`update_task` sona ekleme, router `before`, Undo token'ı, servis ve router testleri.
3. `feat: drag to reorder in the calendar` — `initCalendar` (`sort`, `onUpdate`, `before`, `onMove`), ipucu metni, takvim HTML testi.
4. Manuel test (Chrome + localhost; telefon için Tailscale), security-reviewer, PR: `Closes #<issue>`, CLAUDE.md'de UX3-A işareti, `LEARNING_LOG.md` (3–5 madde). Personal instance'a almadan yedek gerekmez (migration yok).

**PR:** tam suite + ruff yeşil, claude.ai SPEC kopyası yenilenir (SPEC değişen commit'ten sonra).

## Riskler
- Sortable `draggable` seçicisi: Job step'ler açık görevlerden **önce**, biten çipler **sonra** gelir. "Önündeki görev" yaklaşımı bundan etkilenmez, ama Job step'in üstüne ya da bitenlerin altına bırakma davranışı manuel testte Week ve Month'ta, "+n more" ile, hedef filtresi açıkken denenir.
- Eşzamanlı iki sekme: son yazan kazanır (günün sırası tamamen yeniden yazılır); tek kullanıcılı uygulamada kabul.
- MCP ile eklenen görevin sırası: yukarıda kabul edilen sınırlama.
- Telefonda yatay kaydırma ile günler arası sürükleme zor olabilir (UX1-C'den beri var); gün içi sıralama etkilenmez. Sorun olursa Reschedule menüsü yolu kalır.

## plan-reviewer (1. tur, 2026-12-26)
İki engelleyici (hedef filtresi altında indeks kayması, Job step'lerin DOM'da önce gelmesi) ve altı önemli bulgu. Hepsi yukarıya işlendi: indeks yerine `before`, `add_task` sona, Undo'da `ob`/`nb`, kontrol sırası, Month kuralı, ek testler, SPEC bölüm numaraları. Soru: "hedef filtresi açıkken sıralama kapansın mı?" → gerek kalmadı, `before` ile çalışıyor.

## Açık sorular (Fatih)
1. **Month'ta sıralama:** kapsamda (önerilen: aynı kod, ek maliyet yok) mı, sadece Week mi?
2. **Klavye karşılığı:** sıralamanın klavye yolu olmayacak (menüde "Move up/down" da yok). Önerilen: **böyle kalsın**. Alternatif: görev menüsüne "Move up / Move down" satırı (görünür ikon değil, menüde).

## Fatih'in cevapları (2026-12-26)
1. Month'ta da sıralama çalışır (aynı kod). **Evet** (önerilen).
2. Sıralamanın klavye karşılığı olmaz, menüye "Move up / Move down" eklenmez. **Evet** (önerilen).
