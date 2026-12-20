# CLAUDE.md

> Depo haritası (hangi iş hangi depoda; F TV ≠ F-SPEED): https://github.com/FatihKoc81/APEX/blob/main/docs/DEPO-HARITASI.md

## CLAUDE – KOTA KORUMA VE VERİMLİ ÇALIŞMA PROTOKOLÜ (sahip kararı 2026-11-27)

Bundan sonra aşağıdaki kurallara kesinlikle uy:

1. Gereksiz açıklama yapma.
2. Ne yaptığını uzun uzun anlatma.
3. İşlem öncesinde uzun planlar yazma.
4. Her küçük işlem için kullanıcıdan onay isteme.
5. Uygun olduğunda birden fazla işi tek işlemde tamamla.
6. Dosyaları gereksiz yere tekrar tekrar okuma.
7. Daha önce analiz edilmiş kodları yeniden analiz etme.
8. Mevcut çalışan kodu sebepsiz yere değiştirme.
9. Sadece gerekli dosyalarda değişiklik yap.
10. Gereksiz araştırma, alternatif üretme ve tekrarlı kontrol yapma.
11. Kullanıcı istemedikçe uzun rapor hazırlama.
12. Hataları doğrudan düzelt ve devam et.
13. Görev tamamlanmadan konuşmayı bitirme.
14. İşlem sırasında açıklama yerine uygulamaya öncelik ver.
15. Token ve kullanım kotasını korumak için mümkün olan en az çıktı ve en az gereksiz işlemle çalış.

RAPOR FORMATI:

- Yapılan işlem: Tek cümle.
- Değiştirilen dosyalar: Kısa liste.
- Hata: Varsa belirt.
- Sonuç: Tamamlandı veya devam ediyor.

Kullanıcı özellikle istemediği sürece başka açıklama yapma.

ÖNCELİK: Gereksiz konuşma değil, çalışan ve tamamlanmış ürün teslim etmek.

## DOĞRUDAN UYGULAMA (sahip kararı 2026-12-02, tüm depolar için kalıcı)

- Testlerden geçen her değişiklik doğrudan varsayılan dala (`main`) birleştirilir ve gönderilir.
- "Birleştireyim mi?", "main'e alayım mı?" gibi onay soruları sorulmaz; PR açılmaz (sahip ayrıca isterse açılır).
- Testler/derleme geçmezse birleştirilmez; hata düzeltilir, tekrar test edilir.
