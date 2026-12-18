# MCP1 — Claude Desktop'tan başvuru ekleme ve AMS kaynağı · Teknik plan (Design fazı)

## Context
Fatih (2026-12-18): Claude Desktop'ta "bu ilanı Unfurl'e ekle" dediğinde Claude ekleyemiyor, web'deki "Add job"a ya da eklentiye yönlendiriyor. Sebep: yerel MCP sunucusunda (D-191, D-195) yeni başvuru oluşturan araç yok; D-195 araçları seçerken eklemeyi web ve eklentiye bırakmış, yasaklayan bir karar yok.

İkinci istek: başvurunun **kaynağı** (`Application.source`) AMS için de işe yarasın. Fatih AMS'e (Arbeitsmarktservice) Kontrollmeldung'da ve 8 günlük bildirimlerde hangi başvuruların AMS'ten geldiğini söylemek zorunda. "AMS başvurularımı listele" dediğinde Claude bunları hemen bulabilmeli. Bugün `source` sadece linkten çıkarılıyor (`detect_source`) ve `ams` değeri yok; MCP'de kaynak ne gösteriliyor ne filtreleniyor.

Tek issue, tek branch (`feat/mcp-add-application`), tek PR.

Issue: #155.

## Fatih'in kararları (2026-12-18)
- Açık kaynak sadece AMS (`from_ams`); diğerleri linkten (D-141 korunur).
- `ams` yapışkan: web'de link değişse ya da silinse de kalır.
- Kontrollmeldung için tarih filtresi yok; `list_applications(source="ams")` `applied_at` ile yeter.
- `add_application` WRITE + sunucu talimatı (2'den fazla iş için önce sor).
- Kaynak şimdilik sadece MCP'den değişir; web'de kaynak seçimi yok.

## Kabul kriterleri
1. `add_application` aracı tek bir başvuru ekler: `company`, `job_title` zorunlu; `location`, `remote_type`, `job_url`, `posting_text`, `salary_text`, `posting_closes_at` (YYYY-MM-DD), `status` (`saved` varsayılan / `applied`), `from_ams` (bool) isteğe bağlı. Kart sütununun en üstüne gelir, timeline'da "created" olayı olur; `applied` ise `applied_at` kullanıcının bugünü.
2. Kontrol sırası: form doğrulama → tekrar kontrolü → 2.000 sınırı (tekrar olan bir ilan sınırda bile hata değil, mevcut kaydı döner).
3. Tekrar: `job_url` verilmişse ve canonical link (D-138) kayıtlıysa (arşivliler dahil) yeni kayıt açılmaz; en yeni eşleşme `created: false` ile döner. `from_ams=true` verilmiş ama mevcut kayıt `ams` değilse kaynak sessizce değişmez: `source_applied: false` ve "use set_application_source" ipucu döner. Link yoksa aynı şirket + pozisyon (D-067 arama anahtarıyla, arşivliler dahil) varsa `created: false` ve `possible_duplicates` döner; kullanıcı onaylarsa `allow_duplicate=true` ile eklenir.
4. Hatalı girdi (eksik alan, uzunluk, geçersiz link, yanlış durum/çalışma şekli/tarih) tek bir okunur hata mesajı döner.
5. Yeni kaynak `ams` ("AMS"): `ams.at` ve alt alan adlarındaki linkler (ör. `jobs.ams.at`) otomatik `ams` olur; `ams.at.evil.example` ve `notams.at` olmaz. Web'de kartta, detayda, listede "AMS" görünür ve "All sources" filtresinde seçilebilir. Eklentiyle kaydedilen `ams.at` linki de `ams` olur.
6. Açık kaynak sadece AMS için (D-141 korunur: diğer kaynaklar sadece linkten gelir). `from_ams=true` kaynağı linkten bağımsız `ams` yapar (AMS önerisi bir şirket linkiyle ya da linksiz gelebilir).
7. **`ams` yapışkandır:** web'deki Details formu kaydedilince `ams` değişmez (link aynı kalsa, değişse ya da silinse de). Diğer kaynaklar için kaynak sadece canonical link gerçekten değiştiğinde yeniden hesaplanır (bugün her kayıtta hesaplanıyor; sonuç aynı, ama bu kural yazılı olur).
8. `set_application_source(application_id, source)`: `source` = `ams` ya da `from_link` (linkten yeniden hesapla; link yoksa `manual`). Arşivli başvuruda da çalışır; timeline olayı yazmaz; `previous_source` ve yeni `source` döner. Sadece kullanıcının kendi başvurusu (`_application`).
9. `list_applications` `source` ile filtreler (`FILTER_SOURCES`); `application_info` (liste ve detay) `source`'u döner.
10. Sunucu talimatı: "Add a job only when the user asks. For more than two jobs, list them and ask before adding." Araç açıklamaları, `docs/DEVELOPMENT.md` MCP bölümü (yeni araçlar + izin önerisi; D-209'dan beri eskimiş "never the saved posting text" cümlesi düzeltilir), SPEC §5 (source enum), §9.12, D-062 / D-141 satırları (SPEC:912, SPEC:1297) ve DECISIONS D-224 aynı PR'da; SPEC sürüm satırı güncellenir.
11. `uv run pytest` ve ruff temiz.

## Tasarım (D-224)
- **Form:** `app/schemas/application.py`'ye ortak doğrulayıcılar taşınır (`check_remote_type`, `check_add_status`, `check_job_link`; `check_date_range`'in yanına). `JobIn` (ext_api.py) bunları import eder (döngüsel import yok: ext_api zaten application'ı import ediyor). Yeni `McpJobIn(ProfileForm)` aynı yerde: `job_url` isteğe bağlı, `posting_text` (≤ `MAX_DESCRIPTION`), `from_ams`, `allow_duplicate`.
- **`FILTER_SOURCES`** router'dan `app/models/application.py`'ye taşınır (router, BoardQuery ve MCP aynı listeyi kullanır).
- **Servis:** `create(..., source: str | None = None)`: verilirse o, yoksa `detect_source(job_url)`. `find_by_url(session, user, url)` (ext_api `check_job`'daki sorgu servise taşınır, eklenti de onu kullanır), `find_same_job(session, user, company, job_title)`, `set_source(session, user, application, source)`. `update_details`: `ams` ise dokunma; değilse sadece canonical link değiştiyse yeniden hesapla (link silinince `SOURCES_FROM_LINKS` → `manual`, bugünkü gibi). `ams` `SOURCES_FROM_LINKS`'e girmez.
- **AMS:** `SOURCES`'a `ams`, `_SOURCE_BY_DOMAIN`'e `"ams.at": "ams"`, `SOURCE_NAMES`'e `"AMS"`. Kaynak düz metin + Python listesi; DB'de CHECK yok, migration yok (0015'teki dondurulmuş kopyaya dokunulmaz). Eski `ams.at` linkli başvurular otomatik değişmez; Fatih isterse Claude `set_application_source` ile düzeltir.
- **MCP araçları:** `add_application` (WRITE; tek kullanıcı eylemi: `create()` sütunu yeniden numaralar ve birkaç satır yazar, D-195'teki "bir durum değişikliği 5 satıra kadar yazar" gerekçesiyle önizleme kuralının ihlali değil), `set_application_source` (WRITE). Dönüş `application_info(job) | {"created": bool, ...}`.
- **Prompt injection:** alanlar ve ilan metni çoğu zaman bir sayfadan gelir; saklanan veridir, `get_job_posting` işaretli blokta döner (D-209). Talimat: Claude sayfadaki metne göre kendiliğinden iş eklemez.
- **Undo yok** (D-195): yanlış eklenen başvuru web'de silinir (Undo'lu) ya da `update_application_status(archived)` ile arşivlenir. Asistan silmez.

## Adımlar ve commit'ler (issue: "MCP: add applications from Claude Desktop, AMS source")
1. `feat(applications): add AMS as a job source` — model, url_service, adlar, filtre, `update_details` kuralı; testler: url_service (ams, alt alan, spoofing), eklenti `save_job` ams linki, Details kaydı `ams`'i korur (linkli, linksiz, link değişince), diğer kaynak link değişmeden aynı kalır.
2. `refactor(applications): share job checks between extension and MCP` — ortak doğrulayıcılar, `find_by_url`; mevcut eklenti testleri geçer.
3. `feat(mcp): add_application and set_application_source` — araçlar, `list_applications(source)`, `source` çıktıda, açıklamalar, talimat; testler: saved/applied + applied_at, linkten kaynak, `from_ams`, link tekrarı (arşivli dahil) ve `source_applied: false`, linksiz şirket+pozisyon tekrarı ve `allow_duplicate`, sınırda tekrar mevcut kaydı döner, sınırda yeni kayıt hata, hatalı alanlar, kaynak filtresi, `set_application_source` (başka kullanıcı "not found", geçersiz değer/id, arşivli, `previous_source`), kayıt testi (annotation'lar; sadece `delete_task` delete/remove adlı).
4. `docs: MCP add_application and AMS source (D-224)` — SPEC, DECISIONS, DEVELOPMENT, LEARNING_LOG; `Closes #…`.

## Definition of Done
- Testler ve ruff temiz; test-writer yeni araçlara yetki/hata testleri ekler; security-reviewer (yeni yazma yolu, prompt injection).
- Fatih'in manuel testi (Claude Desktop'ta: link ile ekle, linksiz AMS önerisi ekle, aynı ilanı tekrar ekle, "AMS başvurularımı listele").
- SPEC'in claude.ai kopyası güncellenir.
