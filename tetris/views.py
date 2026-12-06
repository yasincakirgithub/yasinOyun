from django.shortcuts import render

LEVELS = list(range(1, 11))


def _parse_level(raw):
    """Sorgu parametresindeki seviyeyi 1..10 aralığına güvenli şekilde indirger."""

    try:
        level = int(raw)
    except (TypeError, ValueError):
        return 1
    if level not in LEVELS:
        return 1
    return level


def _parse_flag(raw):
    """'0' değeri kapalı, diğer tüm değerler (ve eksik değer) açık kabul edilir."""

    return '0' if raw == '0' else '1'


def home(request):
    """Tetris ana sayfası: zorluk ve seçeneklerin tanıtıldığı giriş ekranı."""

    return render(request, 'tetris/home.html', {
        'levels': LEVELS,
        'default_level': 1,
    })


def play(request):
    """Tek kişilik Tetris oyun ekranı. Oyun tamamen tarayıcıda çalışır."""

    return render(request, 'tetris/game.html', {
        'start_level': _parse_level(request.GET.get('level')),
        'ghost': _parse_flag(request.GET.get('ghost')),
        'sound': _parse_flag(request.GET.get('sound')),
    })
