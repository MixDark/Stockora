from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class PasswordResetFlowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='stockora-user',
            password='OriginalPassword!928',
        )
        self.reset_url = reverse('account_reset_password')

    def test_reset_starts_by_requesting_username(self):
        response = self.client.get(self.reset_url)

        self.assertContains(response, 'name="username"')
        self.assertNotContains(response, 'name="captcha_answer"')

    def test_unknown_username_does_not_advance_to_captcha(self):
        response = self.client.post(self.reset_url, {
            'form_step': '1',
            'username': 'missing-user',
        })

        self.assertEqual(response.context['step'], 1)
        self.assertContains(response, 'No existe ningún usuario activo')
        self.assertNotIn('password_reset_username', self.client.session)

    def test_existing_username_advances_to_visual_captcha(self):
        response = self.client.post(self.reset_url, {
            'form_step': '1',
            'username': self.user.username,
        })

        self.assertEqual(response.context['step'], 2)
        self.assertIn('password_reset_captcha', self.client.session)
        image_response = self.client.get(reverse('account_reset_captcha_image'))
        self.assertEqual(image_response['Content-Type'], 'image/svg+xml')
        for character in self.client.session['password_reset_captcha']:
            self.assertContains(image_response, f'>{character}</text>')

    def test_password_cannot_be_changed_without_captcha_verification(self):
        response = self.client.post(self.reset_url, {
            'form_step': '3',
            'password1': 'AnotherSecurePassword!123',
            'password2': 'AnotherSecurePassword!123',
        })

        self.user.refresh_from_db()
        self.assertRedirects(response, self.reset_url)
        self.assertTrue(self.user.check_password('OriginalPassword!928'))

    def test_verified_captcha_allows_password_reset(self):
        self.client.post(self.reset_url, {
            'form_step': '1',
            'username': self.user.username,
        })
        captcha_code = self.client.session['password_reset_captcha']

        response = self.client.post(self.reset_url, {
            'form_step': '2',
            'captcha_answer': captcha_code.lower(),
        })
        self.assertEqual(response.context['step'], 3)

        response = self.client.post(self.reset_url, {
            'form_step': '3',
            'password1': 'AnotherSecurePassword!123',
            'password2': 'AnotherSecurePassword!123',
        })

        self.user.refresh_from_db()
        self.assertRedirects(response, reverse('account_login'))
        self.assertTrue(self.user.check_password('AnotherSecurePassword!123'))
        self.assertNotIn('password_reset_username', self.client.session)

    def test_wrong_captcha_refreshes_challenge_and_keeps_user_step(self):
        self.client.post(self.reset_url, {
            'form_step': '1',
            'username': self.user.username,
        })
        with patch(
            'accounts.views._generate_captcha',
            side_effect=lambda request: request.session.__setitem__(
                'password_reset_captcha', 'NEWABC'
            ),
        ) as generate:
            response = self.client.post(self.reset_url, {
                'form_step': '2',
                'captcha_answer': 'WRONG1',
            })

        self.assertEqual(response.context['step'], 2)
        self.assertContains(response, 'Código incorrecto')
        self.assertEqual(self.client.session['password_reset_captcha'], 'NEWABC')
        self.assertFalse(self.client.session['password_reset_captcha_verified'])
        generate.assert_called_once()
