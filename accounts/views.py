import os
import random
import secrets
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Sum, Count, Q
from django.http import HttpResponse, Http404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from datetime import timedelta
from django.conf import settings

from .audit import log_action
from .decorators import admin_required, manager_required
from .models import User, AuditLog


def dashboard(request):
    if not request.user.is_authenticated:
        return redirect('account_login')

    from products.models import Product, Category
    from inventory.models import StockItem, StockMovement, Warehouse
    from sales.models import Sale
    from notifications.models import StockAlert

    today = timezone.now().date()
    thirty_days_ago = today - timedelta(days=30)
    threshold = getattr(settings, 'LOW_STOCK_DEFAULT_THRESHOLD', 10)

    total_products = Product.objects.filter(is_active=True).count()
    total_warehouses = Warehouse.objects.filter(is_active=True).count()
    low_stock_count = StockItem.objects.filter(quantity__lte=threshold, quantity__gt=0).count()
    out_of_stock_count = StockItem.objects.filter(quantity=0).count()
    monthly_sales = Sale.objects.filter(
        created_at__date__gte=thirty_days_ago, status=Sale.STATUS_COMPLETED
    ).count()
    recent_movements = StockMovement.objects.select_related(
        'product', 'from_warehouse', 'to_warehouse', 'performed_by'
    ).order_by('-created_at')[:10]
    active_alerts = StockAlert.objects.filter(
        status=StockAlert.STATUS_ACTIVE
    ).select_related('product', 'warehouse')[:5]
    unread_notifications_count = request.user.notifications.filter(is_read=False).count()
    low_stock_products = StockItem.objects.filter(
        quantity__lte=threshold, quantity__gt=0
    ).select_related('product', 'warehouse').order_by('quantity')[:8]
    top_categories = Category.objects.annotate(
        product_count=Count('products', filter=Q(products__is_active=True))
    ).filter(product_count__gt=0).order_by('-product_count')[:5]

    context = {
        'total_products': total_products,
        'total_warehouses': total_warehouses,
        'low_stock_count': low_stock_count,
        'out_of_stock_count': out_of_stock_count,
        'monthly_sales': monthly_sales,
        'recent_movements': recent_movements,
        'active_alerts': active_alerts,
        'unread_notifications_count': unread_notifications_count,
        'low_stock_products': low_stock_products,
        'top_categories': top_categories,
    }
    return render(request, 'dashboard.html', context)


@login_required
def profile(request):
    if request.method == 'POST':
        user = request.user
        user.first_name = request.POST.get('first_name', '').strip()
        user.last_name  = request.POST.get('last_name', '').strip()
        user.phone      = request.POST.get('phone', '').strip()
        user.company    = request.POST.get('company', '').strip()
        if 'avatar' in request.FILES:
            avatar_file = request.FILES['avatar']
            _, ext = os.path.splitext(avatar_file.name)
            if ext.lower() not in {'.jpg', '.jpeg', '.png', '.webp', '.gif'}:
                messages.error(request, 'Solo se permiten imágenes JPG, PNG, WEBP o GIF.')
                return redirect('accounts:profile')
            if avatar_file.size > 2 * 1024 * 1024:
                messages.error(request, 'La imagen no puede superar 2 MB.')
                return redirect('accounts:profile')
            user.avatar = avatar_file
        user.save()
        log_action(request, 'update', user, {'action': 'profile_update'})
        messages.success(request, 'Perfil actualizado correctamente.')
        return redirect('accounts:profile')
    return render(request, 'accounts/profile.html', {'profile_user': request.user})


@login_required
@admin_required
def audit_log_view(request):
    logs = AuditLog.objects.select_related('user').order_by('-timestamp')[:200]
    return render(request, 'accounts/audit_log.html', {'logs': logs})


@login_required
@admin_required
def user_list(request):
    users = User.objects.all().order_by('username')
    return render(request, 'accounts/user_list.html', {
        'users': users,
        'role_choices': User.ROLE_CHOICES,
    })


@login_required
@admin_required
def user_create(request):
    if request.method == 'POST':
        username  = request.POST.get('username', '').strip()
        email     = request.POST.get('email', '').strip()
        first_name = request.POST.get('first_name', '').strip()
        last_name  = request.POST.get('last_name', '').strip()
        role      = request.POST.get('role', User.ROLE_READONLY)
        password1 = request.POST.get('password1', '')
        password2 = request.POST.get('password2', '')
        if not username:
            messages.error(request, 'El nombre de usuario es obligatorio.')
        elif User.objects.filter(username=username).exists():
            messages.error(request, f'El usuario "{username}" ya existe.')
        elif password1 != password2:
            messages.error(request, 'Las contraseñas no coinciden.')
        elif role not in [r[0] for r in User.ROLE_CHOICES]:
            messages.error(request, 'Rol no válido.')
        else:
            try:
                validate_password(password1)
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
            else:
                user_obj = User.objects.create_user(
                    username=username,
                    email=email,
                    first_name=first_name,
                    last_name=last_name,
                    password=password1,
                    role=role,
                )
                log_action(request, 'create', user_obj, {'role': role})
                messages.success(request, f'Usuario {user_obj.username} creado correctamente.')
    return redirect('accounts:user_list')


@login_required
@admin_required
def user_reset_password(request, pk):
    target = get_object_or_404(User, pk=pk)
    if request.method == 'POST':
        password1 = request.POST.get('password1', '')
        password2 = request.POST.get('password2', '')
        if password1 != password2:
            messages.error(request, 'Las contraseñas no coinciden.')
        else:
            try:
                validate_password(password1, user=target)
            except ValidationError as exc:
                for msg in exc.messages:
                    messages.error(request, msg)
            else:
                target.set_password(password1)
                target.must_change_password = True
                target.save()
                log_action(request, 'update', target, {'action': 'password_reset'})
                messages.success(request, f'Contraseña de {target.username} actualizada. El usuario deberá cambiarla al iniciar sesión.')
    return redirect('accounts:user_list')


@login_required
def force_change_password(request):
    """Fuerza al usuario a cambiar su contraseña antes de continuar."""
    if not request.user.must_change_password:
        return redirect('accounts:dashboard')
    # Consumir mensajes pendientes (ej. login/logout de allauth) para que no aparezcan aquí
    from django.contrib.messages import get_messages as _get_messages
    list(_get_messages(request))
    error = None
    if request.method == 'POST':
        password1 = request.POST.get('password1', '')
        password2 = request.POST.get('password2', '')
        if password1 != password2:
            error = 'Las contraseñas no coinciden.'
        else:
            try:
                validate_password(password1, user=request.user)
            except ValidationError as exc:
                error = ' '.join(exc.messages)
            else:
                request.user.set_password(password1)
                request.user.must_change_password = False
                request.user.save()
                update_session_auth_hash(request, request.user)
                log_action(request, 'update', request.user, {'action': 'force_password_change'})
                return render(request, 'accounts/force_change_password.html', {'success': True})
    return render(request, 'accounts/force_change_password.html', {'error': error})


@login_required
@admin_required
def user_toggle_active(request, pk):
    if request.method == 'POST':
        target = get_object_or_404(User, pk=pk)
        if target == request.user:
            messages.error(request, 'No puedes desactivar tu propia cuenta.')
        else:
            target.is_active = not target.is_active
            target.save()
            estado = 'activado' if target.is_active else 'desactivado'
            log_action(request, 'update', target, {'is_active': target.is_active})
            messages.success(request, f'Usuario {target.username} {estado}.')
    return redirect('accounts:user_list')


@login_required
@admin_required
def user_edit(request, pk):
    if request.method == 'POST':
        target = get_object_or_404(User, pk=pk)
        target.first_name = request.POST.get('first_name', '').strip()
        target.last_name = request.POST.get('last_name', '').strip()
        target.email = request.POST.get('email', '').strip()
        target.save()
        log_action(request, 'update', target, {'action': 'user_edit'})
        messages.success(request, f'Usuario {target.username} actualizado correctamente.')
    return redirect('accounts:user_list')


@login_required
@admin_required
def user_delete(request, pk):
    if request.method == 'POST':
        target = get_object_or_404(User, pk=pk)
        if target == request.user:
            messages.error(request, 'No puedes eliminar tu propia cuenta.')
            return redirect('accounts:user_list')
        username = target.username
        try:
            log_action(request, 'delete', target)
            target.delete()
            messages.success(request, f'Usuario {username} eliminado correctamente.')
        except Exception:
            messages.error(request, f'No se puede eliminar el usuario {username}.')
    return redirect('accounts:user_list')


@login_required
@admin_required
def user_change_role(request, pk):
    if request.method == 'POST':
        target = get_object_or_404(User, pk=pk)
        new_role = request.POST.get('role', '')
        valid_roles = [r[0] for r in User.ROLE_CHOICES]
        if new_role not in valid_roles:
            messages.error(request, 'Rol no válido.')
        else:
            target.role = new_role
            target.save()
            log_action(request, 'update', target, {'role': new_role})
            messages.success(request, f'Rol de {target.username} actualizado a {target.get_role_display()}.')
    return redirect('accounts:user_list')


def _generate_captcha(request):
    """Genera un código CAPTCHA alfanumérico y lo guarda en sesión."""
    alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    answer = ''.join(secrets.choice(alphabet) for _ in range(6))
    request.session['password_reset_captcha'] = answer
    return answer


def password_reset_captcha(request):
    """Gestiona los pasos de usuario, CAPTCHA y nueva contraseña."""
    if request.method == 'POST':
        form_step = request.POST.get('form_step', '1')

        if form_step == '1':
            username = request.POST.get('username', '').strip()
            if not username:
                return render(request, 'account/password_reset.html', {
                    'step': 1,
                    'username_error': 'Ingresa tu nombre de usuario.',
                })

            if not User.objects.filter(username=username, is_active=True).exists():
                return render(request, 'account/password_reset.html', {
                    'step': 1,
                    'username_value': username,
                    'username_error': 'No existe ningún usuario activo con ese nombre.',
                })

            request.session['password_reset_username'] = username
            request.session['password_reset_captcha_verified'] = False
            _generate_captcha(request)
            return render(request, 'account/password_reset.html', {'step': 2})

        if form_step == '2':
            username = request.session.get('password_reset_username')
            if not username:
                return redirect('account_reset_password')

            if request.POST.get('captcha_action') == 'back':
                request.session.pop('password_reset_username', None)
                request.session.pop('password_reset_captcha', None)
                request.session.pop('password_reset_captcha_verified', None)
                return redirect('account_reset_password')

            if request.POST.get('captcha_action') == 'refresh':
                _generate_captcha(request)
                return render(request, 'account/password_reset.html', {'step': 2})

            expected = request.session.get('password_reset_captcha')
            user_answer = request.POST.get('captcha_answer', '').strip().upper()
            if not expected or not secrets.compare_digest(user_answer, expected):
                _generate_captcha(request)
                return render(request, 'account/password_reset.html', {
                    'step': 2,
                    'captcha_error': 'Código incorrecto. Inténtalo de nuevo.',
                })

            request.session['password_reset_captcha_verified'] = True
            request.session.pop('password_reset_captcha', None)
            return render(request, 'account/password_reset.html', {'step': 3})

        if form_step == '3':
            username = request.session.get('password_reset_username')
            if not username or not request.session.get('password_reset_captcha_verified'):
                return redirect('account_reset_password')

            user_obj = User.objects.filter(username=username, is_active=True).first()
            if user_obj is None:
                request.session.pop('password_reset_username', None)
                request.session.pop('password_reset_captcha_verified', None)
                return render(request, 'account/password_reset.html', {
                    'step': 1,
                    'username_error': 'No existe ningún usuario activo con ese nombre.',
                })

            from .forms import UserResetPasswordForm
            form = UserResetPasswordForm(request.POST, user=user_obj)
            if form.is_valid():
                user_obj.set_password(form.cleaned_data['password1'])
                user_obj.save()
                request.session.pop('password_reset_username', None)
                request.session.pop('password_reset_captcha_verified', None)
                messages.success(request, 'Contraseña actualizada. Ya puedes iniciar sesión.')
                return redirect('account_login')

            errors = {
                field: error_list[0]
                for field, error_list in form.errors.items()
            }
            return render(request, 'account/password_reset.html', {
                'step': 3,
                'errors': errors,
            })

    request.session.pop('password_reset_username', None)
    request.session.pop('password_reset_captcha', None)
    request.session.pop('password_reset_captcha_verified', None)
    return render(request, 'account/password_reset.html', {'step': 1})


@never_cache
def password_reset_captcha_image(request):
    """Devuelve el CAPTCHA de la sesión como SVG con ruido visual."""
    code = request.session.get('password_reset_captcha')
    if not code:
        raise Http404('No hay un CAPTCHA activo.')

    chars = []
    for index, character in enumerate(code):
        x = 35 + index * 43
        y = random.randint(63, 78)
        angle = random.randint(-18, 18)
        chars.append(
            f'<text x="{x}" y="{y}" transform="rotate({angle} {x} {y})" '
            'font-family="Arial, sans-serif" font-size="48" font-weight="700" '
            f'fill="#7187b5">{character}</text>'
        )

    noise = []
    for _ in range(35):
        x = random.randint(8, 292)
        y = random.randint(8, 102)
        radius = random.randint(1, 2)
        noise.append(f'<circle cx="{x}" cy="{y}" r="{radius}" fill="#7890bd"/>')
    for _ in range(4):
        x1, y1 = random.randint(0, 300), random.randint(0, 110)
        x2, y2 = random.randint(0, 300), random.randint(0, 110)
        noise.append(
            f'<path d="M{x1} {y1} L{x2} {y2}" stroke="#8da0c3" '
            'stroke-width="1.5" opacity=".7"/>'
        )

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="110" '
        'viewBox="0 0 300 110">'
        '<rect width="300" height="110" rx="18" fill="#fffef0"/>'
        f'{"".join(noise)}{"".join(chars)}'
        '</svg>'
    )
    return HttpResponse(svg, content_type='image/svg+xml')


@login_required
@admin_required
def audit_log_export(request):
    logs = AuditLog.objects.select_related('user').order_by('-timestamp')
    lines = []
    for log in logs:
        user = log.user.username if log.user else 'Sistema'
        line = f"{log.timestamp:%Y-%m-%d %H:%M:%S}\t{user}\t{log.action}\t{log.model_name}\t{log.ip_address or '-'}\t{log.changes or '-'}"
        lines.append(line)
    content = '\n'.join(lines)
    response = HttpResponse(content, content_type='text/plain')
    response['Content-Disposition'] = 'attachment; filename="audit_log.txt"'
    return response

