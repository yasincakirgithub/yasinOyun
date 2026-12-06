from django.test import SimpleTestCase


class TetrisPagesTests(SimpleTestCase):
    """Tetris ana sayfası ve oyun ekranının temel davranışları."""

    def test_home_page_renders(self):
        response = self.client.get('/tetris/')

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tetris/home.html')
        self.assertContains(response, 'Tetris')

    def test_play_page_renders(self):
        response = self.client.get('/tetris/oyna/')

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tetris/game.html')
        self.assertContains(response, 'tetris/js/game.js')
        self.assertContains(response, 'board-canvas')

    def test_play_page_passes_query_options(self):
        response = self.client.get('/tetris/oyna/?level=5&ghost=0&sound=0')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-start-level="5"')
        self.assertContains(response, 'data-ghost="0"')
        self.assertContains(response, 'data-sound="0"')

    def test_play_page_falls_back_to_safe_defaults(self):
        response = self.client.get('/tetris/oyna/?level=999&ghost=x')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['start_level'], 1)
        self.assertEqual(response.context['ghost'], '1')
        self.assertContains(response, 'data-start-level="1"')
        self.assertContains(response, 'data-ghost="1"')
