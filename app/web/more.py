"""The More menu's screens for a customer: the hub (/app/more) and Personal info.

Personal info has three pages that share a sub-navigation: Overview, Edit details and Security. There is no password
in this app, so changing anything that matters starts with "confirm it's you": a fresh SMS code to the number on the
account. That confirmation (a signed cookie, ke_stepup) lasts ten minutes and belongs to one person. Changing the phone
number also needs a code sent to the NEW number (a signed cookie, ke_newphone, carries the number until it is proven).
Neither cookie is a session and neither can be used as one.
"""
import re
import uuid
from datetime import timedelta

from fastapi import Depends, Form, Request

from app import account_deletion, addresses, email_confirm, mail, dish_details, i18n, profile, sms, wallet
from app.auth import normalize_phone
from app.auth import PhoneLocked, RateLimited, normalize_phone, text
from app.payments.provider import ProviderError

PERSONAL = '/app/more/personal'
WALLET = '/app/more/wallet'
AFTER_CODE = {'pin': WALLET + '/pin', 'reset': WALLET + '/pin/reset'}  # the only places a confirmed code may lead
ENTRY_LABEL = {'top_up': 'Top-up', 'order_payment': 'Order payment', 'order_refund': 'Refund'}
METHOD_LABEL = {'mtn_momo': 'MTN MoMo', 'airtel_money': 'Airtel Money'}
STEP_UP_COOKIE, NEW_PHONE_COOKIE = 'ke_stepup', 'ke_newphone'
WALLET_STEP_UP_COOKIE = 'ke_stepup_wallet'  # a code proven for the wallet opens the wallet only, and the reverse
CLAIM_SECONDS = 600


def mount(router, app, *, page, go, db, now, customer, same_origin, set_session, provider, wallet_cfg, payments_cfg,
          simulated_payments, web_cfg, web_error, web_redirect, read_location, write_location, forget):
    auth = app.state.auth
    pin_secret = auth.pin_secret()

    def claim_cookie(request, response, name, token):
        response.set_cookie(name, token, httponly=True, samesite='lax', secure=request.url.scheme == 'https',
                            max_age=CLAIM_SECONDS)

    def stepped_up(request, user, purpose='profile'):
        """A fresh SMS code was proven for this purpose: 'profile' (personal details) or 'wallet' (the PIN)."""
        cookie, kind = (WALLET_STEP_UP_COOKIE, 'stepup-wallet') if purpose == 'wallet' else (STEP_UP_COOKIE, 'stepup')
        token = request.cookies.get(cookie)
        return bool(token) and auth.read_claims(token, kind, user['id'], now()) is not None

    def pending_phone(request, user):
        token = request.cookies.get(NEW_PHONE_COOKIE)
        data = auth.read_claims(token, 'newphone', user['id'], now()) if token else None
        return data.get('phone') if data else None

    def personal(request, template, status=200, **context):
        return page(request, template, status, tab='more', ptab=context.pop('ptab', None), **context)

    # --- the hub -------------------------------------------------------------------------------------------
    @router.get('/account')
    def account_page(user: dict = Depends(customer)):
        return go('/app/more')  # the old address of this page; More took its place

    @router.get('/more')
    def more_page(request: Request, user: dict = Depends(customer)):
        with db() as conn:
            name = conn.execute(text('SELECT full_name FROM users WHERE id = :i'), {'i': user['id']}).scalar()
        if app.state.surface == 'all':  # every screen is here, the courier application too
            courier_link = '/app/courier/apply'
        else:  # the application lives on the courier site; with no address for it, the card is left out
            site = app.state.courier_site_url
            courier_link = f'{site}/app/sign-in' if site else None
        return page(request, 'more.html', user=user, name=(name or '').strip() or None, tab='more',
                    wallet_on=wallet_cfg.enabled, courier_link=courier_link)

    # --- overview ------------------------------------------------------------------------------------------
    def born_text(born, language):
        return f'{born:%d/%m/%Y}' if i18n.normalize(language) == 'fr' else profile.date_text(born)

    @router.get('/more/personal')
    def personal_overview(request: Request, saved: str = '', user: dict = Depends(customer)):
        with db() as conn:
            info = profile.load(conn, user['id'])
        born = info['date_of_birth']
        return personal(request, 'personal.html', ptab='overview', info=info, saved=saved == '1',
                        born=born_text(born, info['language']) if born else None, email_on=app.state.mail is not None,
                        gender=profile.GENDERS.get(info['gender']))

    # --- confirm an email address --------------------------------------------------------------------------
    EMAIL_PAGE = f'{PERSONAL}/email'

    def email_page(request, user, status=200, **context):
        with db() as conn:
            info = profile.load(conn, user['id'])
        return personal(request, 'personal_email.html', status, ptab='overview', info=info, **context)

    def may_confirm(request, user):
        """A confirmed address can sign the account in, so it takes a fresh SMS code first, like any edit."""
        if app.state.mail is None:
            return go(PERSONAL)
        if not stepped_up(request, user):
            return go(f'{PERSONAL}/verify')

    @router.get('/more/personal/email')
    def email_form(request: Request, user: dict = Depends(customer)):
        return may_confirm(request, user) or email_page(request, user, sent=False)

    @router.post('/more/personal/email/send', dependencies=[Depends(same_origin)])
    def email_send(request: Request, user: dict = Depends(customer)):
        refused = may_confirm(request, user)
        if refused:
            return refused
        try:
            with db() as conn:
                language = conn.execute(text('SELECT language FROM users WHERE id = :i'), {'i': user['id']}).scalar()
                tr = i18n.phrases(i18n.normalize(language))
                email_confirm.request(conn, auth, app.state.mail, user['id'], now(),
                                      tr(email_confirm.SUBJECT), tr(email_confirm.BODY))
        except email_confirm.ConfirmError as exc:
            return email_page(request, user, 429, sent=False, error=str(exc))
        except mail.MailError as exc:  # nothing was kept
            return email_page(request, user, 503, sent=False, error=str(exc))
        return email_page(request, user, sent=True)

    @router.post('/more/personal/email', dependencies=[Depends(same_origin)])
    def email_check(request: Request, code: str = Form(''), user: dict = Depends(customer)):
        refused = may_confirm(request, user)
        if refused:
            return refused
        try:
            with db() as conn:  # a wrong code returns False, so the attempt counter commits
                confirmed = email_confirm.confirm(conn, auth, user['id'], code.strip(), now())
        except email_confirm.ConfirmError as exc:
            return email_page(request, user, 409, sent=False, error=str(exc))
        if not confirmed:
            return email_page(request, user, 401, sent=True, error='Invalid or expired code')
        return go(PERSONAL)

    # --- confirm it's really them --------------------------------------------------------------------------
    def verify_page(request, user, status=200, **context):
        return personal(request, 'personal_verify.html', status, ptab='edit', user=user, **context)

    @router.get('/more/personal/verify')
    def verify_form(request: Request, user: dict = Depends(customer)):
        return verify_page(request, user, sent=False)

    @router.post('/more/personal/verify/send', dependencies=[Depends(same_origin)])
    def verify_send(request: Request, user: dict = Depends(customer)):
        try:
            with db() as conn:
                auth.request_code(conn, user['phone'], now())
        except (PhoneLocked, RateLimited) as exc:
            return verify_page(request, user, 429, sent=False, error=str(exc))
        except sms.SmsError as exc:  # nothing was kept, so no hourly request was used up
            return verify_page(request, user, 503, sent=False, error=str(exc))
        return verify_page(request, user, sent=True)

    @router.post('/more/personal/verify', dependencies=[Depends(same_origin)])
    def verify_check(request: Request, code: str = Form(''), user: dict = Depends(customer)):
        with db() as conn:  # a wrong code is returned, not raised, so the attempt counter commits
            result = auth.confirm_code(conn, user['phone'], code, now(), user_id=user['id'])
        if not result.ok:
            locked = result.reason == 'locked'
            message = 'Too many wrong codes. Try again later.' if locked else 'Invalid or expired code'
            return verify_page(request, user, 429 if locked else 401, sent=True, error=message)
        response = go(f'{PERSONAL}/edit')
        claim_cookie(request, response, STEP_UP_COOKIE, auth.sign_claims('stepup', user['id'], now(), CLAIM_SECONDS))
        return response

    # --- edit details --------------------------------------------------------------------------------------
    def local_today():
        """Today's date where the customers are: ages and date limits do not wait for midnight in UTC."""
        return (now() + timedelta(minutes=web_cfg.utc_offset_minutes)).date()

    def edit_page(request, user, form, errors=None, status=200, error=None):
        return personal(request, 'personal_edit.html', status, ptab='edit', form=form, errors=errors or {},
                        genders=profile.GENDERS, today=local_today().isoformat(), error=error)

    @router.get('/more/personal/edit')
    def edit_form(request: Request, user: dict = Depends(customer)):
        if not stepped_up(request, user):
            return go(f'{PERSONAL}/verify')
        with db() as conn:
            info = profile.load(conn, user['id'])
        form = {'full_name': info['full_name'] or '', 'email': info['email'] or '',
                'date_of_birth': info['date_of_birth'].isoformat() if info['date_of_birth'] else '',
                'gender': info['gender'] or '', 'phone': info['phone']}
        return edit_page(request, user, form)

    @router.post('/more/personal/edit', dependencies=[Depends(same_origin)])
    def edit_save(request: Request, full_name: str = Form(''), email: str = Form(''), date_of_birth: str = Form(''),
                  gender: str = Form(''), phone: str = Form(''), user: dict = Depends(customer)):
        if not stepped_up(request, user):
            return go(f'{PERSONAL}/verify')
        form = {'full_name': full_name, 'email': email, 'date_of_birth': date_of_birth, 'gender': gender,
                'phone': phone}
        values, errors = profile.clean_details(form, local_today())
        if errors:
            return edit_page(request, user, form, errors, 400)
        new_phone = values['phone'] if values['phone'] != user['phone'] else None
        try:
            with db() as conn:
                profile.save(conn, user['id'], values, now())
                if new_phone:  # the details are saved; the number moves only after its code is proven
                    auth.request_code(conn, new_phone, now())
        except (PhoneLocked, RateLimited) as exc:
            return edit_page(request, user, form, status=429, error=str(exc))
        except sms.SmsError as exc:
            return edit_page(request, user, form, status=503, error=str(exc))
        if not new_phone:
            return go(f'{PERSONAL}?saved=1')
        response = go(f'{PERSONAL}/phone')
        claim_cookie(request, response, NEW_PHONE_COOKIE,
                     auth.sign_claims('newphone', user['id'], now(), CLAIM_SECONDS, {'phone': new_phone}))
        return response

    # --- the new phone number ------------------------------------------------------------------------------
    def phone_page(request, new, status=200, **context):
        return personal(request, 'personal_phone.html', status, ptab='edit', new=new, **context)

    @router.get('/more/personal/phone')
    def phone_form(request: Request, user: dict = Depends(customer)):
        new = pending_phone(request, user)
        return phone_page(request, new) if new else go(f'{PERSONAL}/edit')

    @router.post('/more/personal/phone', dependencies=[Depends(same_origin)])
    def phone_confirm(request: Request, code: str = Form(''), user: dict = Depends(customer)):
        new = pending_phone(request, user)
        if not new:
            return go(f'{PERSONAL}/edit')
        taken, generation = False, None
        with db() as conn:
            result = auth.confirm_code(conn, new, code, now(), user_id=user['id'])
            if result.ok:
                try:
                    generation = profile.change_phone(conn, user['id'], new, now())
                except profile.PhoneTaken:
                    taken = True
        if not result.ok:
            locked = result.reason == 'locked'
            message = 'Too many wrong codes. Try again later.' if locked else 'Invalid or expired code'
            return phone_page(request, new, 429 if locked else 401, error=message)
        if taken:
            return phone_page(request, new, 409, error="That number can't be used for this account.")
        response = go(f'{PERSONAL}?saved=1')
        set_session(request, response, auth.create_token(user['id'], now(), generation))  # every other session ended
        response.delete_cookie(NEW_PHONE_COOKIE)
        return response

    # --- security ------------------------------------------------------------------------------------------
    @router.get('/more/personal/security')
    def security_page(request: Request, user: dict = Depends(customer)):
        return personal(request, 'personal_security.html', ptab='security')

    # --- deleting the account (app/account_deletion.py) ----------------------------------------------------
    def delete_page(request, user, status=200, sent=False, error=None):
        with db() as conn:
            reasons = account_deletion.blockers(conn, user['id'])
        return personal(request, 'delete_account.html', status, user=user, reasons=reasons, sent=sent, error=error)

    @router.get('/more/delete')
    def delete_form(request: Request, user: dict = Depends(customer)):
        return delete_page(request, user)

    @router.post('/more/delete/send', dependencies=[Depends(same_origin)])
    def delete_send(request: Request, user: dict = Depends(customer)):
        try:
            with db() as conn:
                auth.request_code(conn, user['phone'], now())
        except (PhoneLocked, RateLimited) as exc:
            return delete_page(request, user, 429, error=str(exc))
        except sms.SmsError as exc:
            return delete_page(request, user, 503, error=str(exc))
        return delete_page(request, user, sent=True)

    @router.post('/more/delete', dependencies=[Depends(same_origin)])
    def delete_account(request: Request, code: str = Form(''), user: dict = Depends(customer)):
        with db() as conn:  # a wrong code is returned, not raised, so the attempt counter commits
            result = auth.confirm_code(conn, user['phone'], code, now(), user_id=user['id'])
        if not result.ok:
            locked = result.reason == 'locked'
            message = 'Too many wrong codes. Try again later.' if locked else 'Invalid or expired code'
            return delete_page(request, user, 429 if locked else 401, sent=True, error=message)
        try:
            with db() as conn:
                account_deletion.delete(conn, user['id'], now())
        except account_deletion.Blocked:
            return delete_page(request, user, 409)
        response = forget()
        response.headers['location'] = '/app/welcome?deleted=1'
        for name in (STEP_UP_COOKIE, WALLET_STEP_UP_COOKIE, NEW_PHONE_COOKIE, i18n.COOKIE):
            response.delete_cookie(name)
        return response

    # === wallet ==============================================================================================
    def wallet_user(user: dict = Depends(customer)):
        """The signed-in customer, once the wallet is on. While it is "coming soon" (config/wallet.json, "enabled":
        false) every wallet address except the overview goes back to the overview, and nothing is written."""
        if not wallet_cfg.enabled:
            raise web_redirect(WALLET)
        return user

    wallet_user.allowed_roles = customer.allowed_roles  # still a customer-only guard, as the route-guard test checks

    def wpage(request, template, status=200, **context):
        return page(request, template, status, tab='more', **context)

    def local_time(moment):
        return (moment + timedelta(minutes=web_cfg.utc_offset_minutes)).strftime('%d %b %Y, %H:%M')

    def expire_mine(conn, user_id):
        """A top-up still pending after the wait is timed out when its owner looks (the sweep does the same)."""
        for top_up_id in conn.execute(text("SELECT id FROM wallet_top_ups WHERE user_id = :u AND status = 'pending' "
                                           'AND created_at <= :c'),
                                      {'u': user_id, 'c': now() - timedelta(seconds=payments_cfg.payment_timeout_seconds)}
                                      ).scalars().all():
            wallet.apply_top_up_outcome(conn, top_up_id, 'timed_out', now())

    @router.get('/more/wallet')
    def wallet_overview(request: Request, saved: str = '', user: dict = Depends(customer)):
        if not wallet_cfg.enabled:
            return wpage(request, 'wallet_soon.html')
        with db() as conn:
            expire_mine(conn, user['id'])
            entries = wallet.history(conn, user['id'], 30)
            info = {'balance': wallet.balance(conn, user['id']), 'has_pin': wallet.has_pin(conn, user['id'])}
        rows = [{'label': ENTRY_LABEL[e['kind']], 'order': e['ref'][:8] if e['kind'] != 'top_up' else None,
                 'when': local_time(e['created_at']), 'amount': e['amount_rwf']} for e in entries]
        return wpage(request, 'wallet.html', saved=saved == 'pin', rows=rows, **info)

    # --- top-up ----------------------------------------------------------------------------------------------
    def top_up_form(request, phone, status=200, error=None, form=None, key=None):
        form = form or {'amount': '', 'method': 'mtn_momo', 'payer_phone': phone}
        key = key if key and re.fullmatch(r'[0-9a-f]{32}', key) else uuid.uuid4().hex
        return wpage(request, 'wallet_top_up.html', status, form=form, key=key, error=error, cfg=wallet_cfg,
                     methods=METHOD_LABEL)

    @router.get('/more/wallet/top-up')
    def top_up_page(request: Request, user: dict = Depends(wallet_user)):
        return top_up_form(request, user['phone'])

    @router.post('/more/wallet/top-up', dependencies=[Depends(same_origin)])
    def top_up_submit(request: Request, amount: str = Form(''), method: str = Form(''), payer_phone: str = Form(''),
                      key: str = Form(''), user: dict = Depends(wallet_user)):
        form = {'amount': amount, 'method': method, 'payer_phone': payer_phone}

        def refuse(status, message):
            return top_up_form(request, user['phone'], status, message, form, key)

        raw = amount.strip().replace(',', '')
        if not (raw.isascii() and raw.isdigit() and len(raw) <= 10) or not \
                wallet_cfg.min_top_up_rwf <= int(raw) <= wallet_cfg.max_top_up_rwf:
            return refuse(400, f'Enter a whole amount from {wallet_cfg.min_top_up_rwf:,} to '
                               f'{wallet_cfg.max_top_up_rwf:,} RWF.')
        if method in ('visa', 'mastercard'):
            return refuse(400, 'Cards are not available yet. Use MTN MoMo or Airtel Money.')
        if method not in wallet.METHODS:
            return refuse(400, 'Choose MTN MoMo or Airtel Money.')
        try:
            normalize_phone(payer_phone)
        except ValueError as exc:
            return refuse(400, str(exc))
        try:
            with db() as conn:
                top_up = wallet.start_top_up(conn, provider, user['id'], int(raw), method, payer_phone,
                                             key if re.fullmatch(r'[0-9a-f]{32}', key) else uuid.uuid4().hex,
                                             wallet_cfg, now())
        except ProviderError:
            return refuse(503, 'The mobile money provider could not take this request. Please try again.')
        except ValueError as exc:
            return refuse(400, str(exc))
        return go(f'{WALLET}/top-up/{top_up["id"]}')

    def my_top_up(conn, user, top_up_id):
        expire_mine(conn, user['id'])
        top_up = wallet.get_top_up(conn, user['id'], top_up_id)
        if top_up is None:
            raise web_error(404, 'We could not find that top-up.')
        return top_up

    @router.get('/more/wallet/top-up/{top_up_id}')
    def top_up_status(request: Request, top_up_id: str, user: dict = Depends(wallet_user)):
        with db() as conn:
            top_up = my_top_up(conn, user, top_up_id)
        return wpage(request, 'wallet_top_up_status.html', top_up=top_up, method=METHOD_LABEL[top_up['method']],
                     demo=simulated_payments)

    if simulated_payments:
        @router.post('/more/wallet/top-up/{top_up_id}/demo-approve', dependencies=[Depends(same_origin)])
        def top_up_demo_approve(top_up_id: str, user: dict = Depends(wallet_user)):
            with db() as conn:
                my_top_up(conn, user, top_up_id)
                wallet.apply_top_up_outcome(conn, top_up_id, 'succeeded', now())
            return go(f'{WALLET}/top-up/{top_up_id}')

    # --- confirm it's you (an SMS code), then a PIN page --------------------------------------------------------
    def code_page(request, user, status=200, sent=False, error=None, next_name='reset'):
        return wpage(request, 'wallet_verify.html', status, user=user, sent=sent, error=error, next_name=next_name)

    def next_of(name):
        return name if name in AFTER_CODE else 'reset'

    @router.get('/more/wallet/verify')
    def code_form(request: Request, next: str = 'reset', user: dict = Depends(wallet_user)):
        return code_page(request, user, next_name=next_of(next))

    @router.post('/more/wallet/verify/send', dependencies=[Depends(same_origin)])
    def code_send(request: Request, next: str = Form('reset'), user: dict = Depends(wallet_user)):
        name = next_of(next)
        try:
            with db() as conn:
                auth.request_code(conn, user['phone'], now())
        except (PhoneLocked, RateLimited) as exc:
            return code_page(request, user, 429, next_name=name, error=str(exc))
        except sms.SmsError as exc:
            return code_page(request, user, 503, next_name=name, error=str(exc))
        return code_page(request, user, sent=True, next_name=name)

    @router.post('/more/wallet/verify', dependencies=[Depends(same_origin)])
    def code_check(request: Request, code: str = Form(''), next: str = Form('reset'), user: dict = Depends(wallet_user)):
        name = next_of(next)
        with db() as conn:
            result = auth.confirm_code(conn, user['phone'], code, now(), user_id=user['id'])
        if not result.ok:
            locked = result.reason == 'locked'
            message = 'Too many wrong codes. Try again later.' if locked else 'Invalid or expired code'
            return code_page(request, user, 429 if locked else 401, sent=True, error=message, next_name=name)
        response = go(AFTER_CODE[name])
        claim_cookie(request, response, WALLET_STEP_UP_COOKIE,
                     auth.sign_claims('stepup-wallet', user['id'], now(), CLAIM_SECONDS))
        return response

    # --- the PIN: create, change, reset ----------------------------------------------------------------------
    LOCKED = 'Too many wrong PINs. Try again later, or reset your PIN with a text-message code.'

    def pin_page(request, mode, status=200, error=None, errors=None):
        return wpage(request, 'wallet_pin.html', status, mode=mode, error=error, errors=errors or {},
                     length=wallet_cfg.pin_length)

    def new_pin_of(pin, again):
        """The new PIN, or (None, message): checked before any wrong-PIN count, so typos are never held against anyone."""
        try:
            wallet.check_pin_format(pin, wallet_cfg)
        except ValueError as exc:
            return None, str(exc)
        if pin != again:
            return None, 'The two PINs do not match.'
        return pin, None

    def pin_mode(user_id):
        with db() as conn:
            return 'change' if wallet.has_pin(conn, user_id) else 'create'

    @router.get('/more/wallet/pin')
    def pin_form(request: Request, user: dict = Depends(wallet_user)):
        mode = pin_mode(user['id'])
        if mode == 'create' and not stepped_up(request, user, 'wallet'):
            return go(f'{WALLET}/verify?next=pin')
        return pin_page(request, mode)

    @router.post('/more/wallet/pin', dependencies=[Depends(same_origin)])
    def pin_save(request: Request, current_pin: str = Form(''), pin: str = Form(''), pin_again: str = Form(''),
                 user: dict = Depends(wallet_user)):
        mode = pin_mode(user['id'])
        if mode == 'create' and not stepped_up(request, user, 'wallet'):
            return go(f'{WALLET}/verify?next=pin')
        new, problem = new_pin_of(pin, pin_again)
        if problem:
            return pin_page(request, mode, 400, error=problem)
        with db() as conn:
            if mode == 'create':
                wallet.set_pin(conn, user['id'], new, pin_secret, wallet_cfg, now())
                result = 'ok'
            else:  # a wrong try is returned, not raised, so it is counted
                result = wallet.change_pin(conn, user['id'], current_pin, new, pin_secret, wallet_cfg, now())
        if result == 'wrong':
            return pin_page(request, mode, 401, error='That PIN is not right.')
        if result == 'locked':
            return pin_page(request, mode, 429, error=LOCKED)
        return go(f'{WALLET}?saved=pin')

    @router.get('/more/wallet/pin/reset')
    def reset_form(request: Request, user: dict = Depends(wallet_user)):
        if pin_mode(user['id']) == 'create':
            return go(f'{WALLET}/pin')
        if not stepped_up(request, user, 'wallet'):
            return go(f'{WALLET}/verify?next=reset')
        return pin_page(request, 'reset')

    @router.post('/more/wallet/pin/reset', dependencies=[Depends(same_origin)])
    def reset_save(request: Request, pin: str = Form(''), pin_again: str = Form(''), user: dict = Depends(wallet_user)):
        if pin_mode(user['id']) == 'create':
            return go(f'{WALLET}/pin')
        if not stepped_up(request, user, 'wallet'):
            return go(f'{WALLET}/verify?next=reset')
        new, problem = new_pin_of(pin, pin_again)
        if problem:
            return pin_page(request, 'reset', 400, error=problem)
        with db() as conn:
            wallet.set_pin(conn, user['id'], new, pin_secret, wallet_cfg, now())  # also clears any lock
        return go(f'{WALLET}?saved=pin')

    # === delivery addresses ====================================================================================
    ADDRESS = '/app/more/address'

    def apage(request, template, status=200, **context):
        return page(request, template, status, tab='more', **context)

    @router.get('/more/address')
    def address_list(request: Request, saved: str = '', user: dict = Depends(customer)):
        with db() as conn:
            rows = addresses.list_for(conn, user['id'])
        return apage(request, 'address.html', rows=rows, saved=saved == '1', limit=addresses.MAX_SAVED)

    def map_start(request, user, typed=None):
        """Where the map opens, and whether that is a place the person chose (so the pin counts as picked):
        what they typed, else their default address, else where orders go now, else the city centre."""
        if typed is not None:
            return typed[0], typed[1], True
        with db() as conn:
            default = addresses.default_for(conn, user['id'])
        if default:
            return default['lat'], default['lng'], True
        here = read_location(request)
        if here:
            return here[0], here[1], True
        centre = next((a for a in web_cfg.areas if a.name.lower() == 'city centre'), web_cfg.areas[0])
        return centre.lat, centre.lng, False

    def address_form(request, user, status=200, form=None, errors=None, error=None):
        form = form or {'label': '', 'landmark': '', 'lat': '', 'lng': '', 'area': '', 'make_default': ''}
        typed = None
        try:
            typed = (float(form['lat']), float(form['lng'])) if form['lat'] and form['lng'] else None
        except ValueError:
            typed = None
        lat, lng, known = map_start(request, user, typed)
        return apage(request, 'address_new.html', status, form=form, errors=errors or {}, error=error,
                     lat=lat, lng=lng, known=known, areas=web_cfg.areas)

    @router.get('/more/address/new')
    def address_new_page(request: Request, user: dict = Depends(customer)):
        return address_form(request, user)

    @router.post('/more/address/new', dependencies=[Depends(same_origin)])
    def address_new_save(request: Request, label: str = Form(''), landmark: str = Form(''), lat: str = Form(''),
                         lng: str = Form(''), area: str = Form(''), make_default: str = Form(''),
                         user: dict = Depends(customer)):
        form = {'label': label, 'landmark': landmark, 'lat': lat, 'lng': lng, 'area': area, 'make_default': make_default}
        if not lat.strip() and not lng.strip() and area.strip().isascii() and area.strip().isdigit() \
                and int(area) < len(web_cfg.areas):  # no map (scripts off): the chosen area's centre
            chosen = web_cfg.areas[int(area)]
            lat, lng = str(chosen.lat), str(chosen.lng)
        try:
            with db() as conn:
                row = addresses.add(conn, user['id'], {'label': label, 'landmark': landmark, 'lat': lat, 'lng': lng},
                                    make_default == '1')
        except addresses.AddressError as exc:
            return address_form(request, user, 400, form, exc.errors)
        except addresses.TooManyAddresses as exc:
            return address_form(request, user, 409, form, error=str(exc))
        response = go(f'{ADDRESS}?saved=1')
        if row['is_default']:  # orders go there from now on
            write_location(request, response, row['lat'], row['lng'], row['label'])
        return response

    @router.post('/more/address/{address_id}/default', dependencies=[Depends(same_origin)])
    def address_make_default(request: Request, address_id: str, user: dict = Depends(customer)):
        try:
            with db() as conn:
                row = addresses.set_default(conn, user['id'], address_id)
        except addresses.AddressNotFound:
            raise web_error(404, 'We could not find that address.')
        response = go(ADDRESS)
        write_location(request, response, row['lat'], row['lng'], row['label'])
        return response

    @router.post('/more/address/{address_id}/delete', dependencies=[Depends(same_origin)])
    def address_delete(request: Request, address_id: str, user: dict = Depends(customer)):
        here = read_location(request)
        try:
            with db() as conn:
                gone = next((a for a in addresses.list_for(conn, user['id']) if str(a['id']) == address_id), None)
                addresses.remove(conn, user['id'], address_id)
                default = addresses.default_for(conn, user['id'])
        except addresses.AddressNotFound:
            raise web_error(404, 'We could not find that address.')
        response = go(ADDRESS)
        if gone and here and here == (float(gone['lat']), float(gone['lng']), gone['label']):
            if default:  # orders were going to the deleted address: send them to the new default instead
                write_location(request, response, default['lat'], default['lng'], default['label'])
            else:
                response.delete_cookie('ke_loc')
        return response

    # === rating and review =====================================================================================
    REVIEWS = '/app/more/reviews'

    def reviews_view(request, user, status=200, saved=False, bad_order=None, error=None, form=None, page_error=None):
        with db() as conn:
            rows = dish_details.delivered_for_review(conn, user['id'])
        for row in rows:
            row['when'] = local_time(row['created_at'])
        return page(request, 'reviews.html', status, tab='more', rows=rows, saved=saved, bad_order=bad_order,
                    error=error, form=form or {}, page_error=page_error)

    @router.get('/more/reviews')
    def reviews_page(request: Request, saved: str = '', user: dict = Depends(customer)):
        return reviews_view(request, user, saved=saved == '1')

    @router.post('/more/reviews/{order_id}', dependencies=[Depends(same_origin)])
    def review_save(request: Request, order_id: str, stars: str = Form(''), comment: str = Form(''),
                    user: dict = Depends(customer)):
        raw = stars.strip()
        value = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 3 else 0
        try:
            with db() as conn:
                dish_details.review_order(conn, user['id'], order_id, value, comment)
        except ValueError as exc:
            message = 'Choose 1 to 5 stars.' if str(exc).startswith('Give 1') else str(exc)
            return reviews_view(request, user, 400, bad_order=order_id, error=message,
                                form={'stars': raw, 'comment': comment})
        except dish_details.OrderNotReviewable:
            raise web_error(404, 'We could not find that order.')
        except dish_details.AlreadyReviewed:
            return reviews_view(request, user, 409, page_error='You already rated this order. Each order can be rated once.')
        return go(f'{REVIEWS}?saved=1')

    # === app settings: language, WhatsApp number, about us =====================================================
    LANGUAGE, WHATSAPP = '/app/more/language', '/app/more/whatsapp'

    def language_view(request, user, status=200, saved=False, error=False):
        with db() as conn:
            current = i18n.normalize(profile.load(conn, user['id'])['language'])
        return page(request, 'language.html', status, tab='more', current=current, languages=i18n.LANGUAGES,
                    saved=saved, error=error)

    @router.get('/more/language')
    def language_page(request: Request, saved: str = '', user: dict = Depends(customer)):
        return language_view(request, user, saved=saved == '1')

    @router.post('/more/language', dependencies=[Depends(same_origin)])
    def language_save(request: Request, language: str = Form(''), user: dict = Depends(customer)):
        if language not in i18n.LANGUAGES:
            return language_view(request, user, 400, error=True)
        with db() as conn:
            conn.execute(text('UPDATE users SET language = :l WHERE id = :i'), {'l': language, 'i': user['id']})
        response = go(f'{LANGUAGE}?saved=1')
        response.set_cookie(i18n.COOKIE, language, httponly=True, samesite='lax',
                            secure=request.url.scheme == 'https', max_age=i18n.COOKIE_SECONDS)
        return response

    def whatsapp_view(request, user, status=200, saved=False, error=False, typed=''):
        with db() as conn:
            number = profile.load(conn, user['id'])['whatsapp_phone']
        return page(request, 'whatsapp.html', status, tab='more', number=number, saved=saved, error=error, typed=typed)

    @router.get('/more/whatsapp')
    def whatsapp_page(request: Request, saved: str = '', user: dict = Depends(customer)):
        return whatsapp_view(request, user, saved=saved == '1')

    @router.post('/more/whatsapp', dependencies=[Depends(same_origin)])
    def whatsapp_save(request: Request, whatsapp: str = Form(''), same: str = Form(''), remove: str = Form(''),
                      user: dict = Depends(customer)):
        if remove == '1':
            value = None
        elif same == '1':
            value = user['phone']
        else:
            try:
                value = normalize_phone(whatsapp)
            except ValueError:
                return whatsapp_view(request, user, 400, error=True, typed=whatsapp)
        with db() as conn:
            conn.execute(text('UPDATE users SET whatsapp_phone = :w WHERE id = :i'), {'w': value, 'i': user['id']})
        return go(f'{WHATSAPP}?saved=1')

    @router.get('/more/about')
    def about_page(request: Request, user: dict = Depends(customer)):
        support = web_cfg.support_whatsapp.lstrip('+')
        link = f'https://wa.me/{support}?text=Hello%20Kigali%20Eats%20support' if support else None
        return page(request, 'about.html', tab='more', support_link=link)
