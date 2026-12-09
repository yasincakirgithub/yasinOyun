# Ortak CSS yapısı

Tüm oyunların paylaştığı stiller bu klasörde toplanır. Oyunların kendi
klasörlerinde yalnızca o oyuna özel görünüm (tahta, masa, kart, animasyon)
kalmalıdır.

## Tasarım dili

Platform "Blueprint" temasını kullanır: derin okyanus laciverti zemin
(`--color-bg`), elektrik mavisi birincil vurgu (`--color-accent`) ve sinyal
turuncusu ikincil vurgu (`--color-accent-2`). Başlıklarda `Space Grotesk`,
gövdede `Inter` kullanılır. Yeni bileşenlerde mor/pembe yerine bu token'ları
tercih edin; oyun içi anlam taşıyan renkler (tetromino, bilardo topu, gemi
boyası) kendi dosyalarında kalabilir.

## Dosyalar

| Dosya | Kapsam | Nerede yüklenir |
| --- | --- | --- |
| `theme.css` | Tasarım token'ları (`--color-*`, `--radius-*`), base reset, tipografi, yüzen navbar + altın fiyat widget'ı, `.btn` / `.badge` / `.skip-link` | Tüm sayfalar |
| `home.css` | Oyun lobisi / kurulum sayfaları: `.game-container`, `.game-header`, `.game-card`, `.setup-card`, `.mode-tabs`, `.choice-chip`, `.game-btn`, `.name-field`, `.round-field`, `.option-field`, `.lobby-note`, `.home-error`, yorumlar | Tüm `home.html` sayfaları |
| `game.css` | Oyun içi ortak kabuk: `.hidden`, ortak arka plan, `.game-container`, `.game-header`, `.room-code`, `.player-info` / `.player-section`, `.turn-indicator`, `.opponent-status`, `.game-over`, `.footer`, `.ghost-btn`, `.toast` | Tüm `game_room.html` / `game.html` sayfaları |
| `platform.css` | Ana sayfa / oyun kataloğu | `core/home.html`, `core/games.html` |

## Yükleme sırası

Oyun içi ekranlarda sıra şöyledir:

```django
<link rel="stylesheet" href="{% static_v 'core/css/theme.css' %}">
<link rel="stylesheet" href="{% static_v 'core/css/game.css' %}">
<link rel="stylesheet" href="{% static_v 'mygame/css/game.css' %}">
```

Lobi sayfalarında:

```django
<link rel="stylesheet" href="{% static_v 'core/css/home.css' %}">
<link rel="stylesheet" href="{% static_v 'mygame/css/home.css' %}">
```

`home.css` zaten `theme.css`'i import eder; ayrıca `theme.css` bağlamak
gerekmez.

## Yeni kural eklerken

1. Kural iki veya daha fazla oyunda kullanılacaksa bu klasördeki ilgili
   dosyaya ekle.
2. Yalnızca tek oyuna aitse oyunun kendi CSS dosyasında tut.
3. Oyun CSS'i ortak dosyadan sonra yüklendiği için oyuna özel renk/ölçü
   farkları doğrudan oyun dosyasında override edilebilir.

## Dikkat: kaynak sırası ve eşit özgüllük

Oyun CSS'i sonra yüklendiğinde **eşit özgüllükteki** kurallar ortak dosyayı
ezer. Bu yüzden:

- Oyun dosyası `.game-over h2` gibi ortak bir seçiciyi yeniden tanımlıyorsa,
  `core/css/game.css` içindeki mobil (`@media`) karşılığını da kendi
  dosyasında tanımlamalıdır; aksi hâlde ortak mobil kural etkisiz kalır
  (bkz. `kim`, `sayi`).
- Aynı seçiciyi hem ortak dosyada hem oyun dosyasında tanımlamak yerine,
  yalnızca gerçekten farklı olan özellikleri yaz. Örneğin sadece renk
  değişecekse `.game-over` bloğunun tamamını kopyalama.
- Yeni bir ortak bileşen eklerken önce `core/` içinde arandığından emin ol;
  aynı bloğun ikinci kopyası bakım sırasında ortak düzeltmeleri gizler.

## İstisna: 101 Okey

`okey101` kendi `:root` paletini, `body` görünümünü ve `*` reset'ini
tanımladığı için `theme.css` yüklemez; yalnızca `core/css/game.css` +
`okey101/css/game.css` kullanır. `game.css` içindeki değişkenlerin hepsi
fallback değerli olduğundan bu ekran tema dosyası olmadan da çalışır.
