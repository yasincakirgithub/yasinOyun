# Tetris (tek kişilik)

Klasik Tetris'in tamamen tarayıcıda çalışan, tek kişilik sürümü. Oyun sırasında
sunucuya istek gitmez; skor ve tercihler `localStorage` üzerinde tutulur.

## Rotalar

| URL | Ad | Açıklama |
| --- | --- | --- |
| `/tetris/` | `tetris:home` | Başlangıç seviyesi, hayalet taş ve ses seçenekleri |
| `/tetris/oyna/` | `tetris:play` | Oyun ekranı (`?level=1..10&ghost=0|1&sound=0|1`) |

## Dosyalar

- `views.py` — iki sayfa; seçenekleri güvenli biçimde sorgudan okur.
- `templates/tetris/home.html` — platformun ortak lobi arayüzü.
- `templates/tetris/game.html` — canvas tabanlı oyun ekranı.
- `static/tetris/js/game.js` — oyun motoru (7'li torba, SRS rotasyon, hold,
  ghost, seviye/skor, ses, klavye ve dokunmatik kontroller).
- `static/tetris/css/home.css`, `static/tetris/css/game.css` — sayfa stilleri.

## Kontroller

| Tuş | İşlev |
| --- | --- |
| `←` `→` | Hareket |
| `↓` | Yumuşak düşüş |
| `↑` / `X` | Sağa döndür |
| `Z` / `Ctrl` | Sola döndür |
| `Boşluk` | Sert düşüş |
| `C` / `Shift` | Parçayı sakla |
| `P` / `Esc` | Duraklat / devam |
| `R` | Yeniden başlat |
| `M` | Sesi aç / kapat |

## Doğrulama

```bash
python3 manage.py check
python3 manage.py test tetris -v 2
```
