import { createClient } from 'https://esm.sh/@supabase/supabase-js@2';

(function () {
  var app = document.getElementById('app');
  var tabs = { login: document.getElementById('tab-login'), signup: document.getElementById('tab-signup') };
  var emailRe = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
  var supabase;

  var shield = '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3 4.5 6v5.5c0 4.6 3.2 8.4 7.5 9.5 4.3-1.1 7.5-4.9 7.5-9.5V6z"/><circle cx="12" cy="11.5" r="3"/></svg>';
  var tick = '<svg width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>';
  var head = shield + 'TrustLens';
  var sample = '<div class="sample"><span class="tag">Example check</span>' +
    '<q>The city’s unemployment rate fell to 4.1% in March.</q>' +
    '<div class="row"><span class="pill ok"><i></i>Supported</span><small>2 primary sources</small></div></div>';

  function pw(id, label, ac, extra) {
    return '<div class="field" id="f-' + id + '"><div class="label-row"><label for="' + id + '">' + label + '</label>' + (extra || '') + '</div>' +
      '<div class="control"><input class="input" id="' + id + '" type="password" autocomplete="' + ac + '" placeholder="' + (ac === 'new-password' ? 'At least 8 characters' : 'Your password') + '">' +
      '<button type="button" class="reveal" data-for="' + id + '" aria-label="Show password">Show</button></div>' +
      '<div class="err" id="e-' + id + '"></div>' +
      (ac === 'new-password' ? '<div class="meter" id="meter" data-s="0" aria-hidden="true"><span></span><span></span><span></span><span></span></div><div class="hint"><span id="strength">Use 8+ characters with a mix of letters and numbers</span></div>' : '') + '</div>';
  }
  function txt(id, label, type, ac, ph) {
    return '<div class="field" id="f-' + id + '"><label for="' + id + '">' + label + '</label>' +
      '<input class="input" id="' + id + '" type="' + type + '" autocomplete="' + ac + '" placeholder="' + ph + '"><div class="err" id="e-' + id + '"></div></div>';
  }

  var views = {
    login: function () {
      return '<section class="screen"><div class="brand">' + head + '</div>' + sample +
        '<h1>Welcome back</h1><p class="lede">Log in to see your saved investigations and reports.</p>' +
        '<form id="form" novalidate>' +
        txt('email', 'Email', 'email', 'email', 'you@example.com') +
        pw('password', 'Password', 'current-password', '<a href="#" id="forgot">Forgot password?</a>') +
        '<div class="notice" id="notice" role="status"></div>' +
        '<label class="check"><input type="checkbox" id="remember" checked> Keep me logged in on this device</label>' +
        '<button class="btn" id="submit" type="submit">Log in</button></form>' +
        '<p class="swap">New to TrustLens? <a href="#" data-go="signup">Create an account</a></p></section>';
    },
    signup: function () {
      return '<section class="screen"><div class="brand">' + head + '</div>' +
        '<h1>Check claims before you share them</h1><p class="lede">Create a free account to save every investigation, with its sources and verdict trail.</p>' +
        '<form id="form" novalidate>' +
        txt('name', 'Full name', 'text', 'name', 'Your full name') +
        txt('email', 'Email', 'email', 'email', 'you@example.com') +
        pw('password', 'Password', 'new-password') +
        '<div class="field" id="f-terms"><label class="check"><input type="checkbox" id="terms"> <span>I agree to the <a href="#">Terms</a> and <a href="#">Privacy Policy</a>.</span></label><div class="err" id="e-terms"></div></div>' +
        '<div class="notice" id="notice" role="status"></div>' +
        '<button class="btn" id="submit" type="submit">Create account</button></form>' +
        '<p class="swap">Already have an account? <a href="#" data-go="login">Log in</a></p>' +
        '<p class="note">TrustLens shows its evidence. A verdict is never given without a source you can open.</p></section>';
    }
  };

  function done(kind, name, email, needsConfirmation) {
    var signup = kind === 'signup';
    app.innerHTML = '<section class="screen done"><div class="badge">' + tick + '</div>' +
      '<h1>' + (signup ? 'Account created' + (name ? ', ' + esc(name.split(' ')[0]) : '') : 'You’re logged in') + '</h1>' +
      '<p class="lede">' + (needsConfirmation ? 'Check your inbox for a confirmation link sent to <b>' + esc(email) + '</b>. Confirm your email, then log in.' : 'Signed in as <b>' + esc(email) + '</b>.') + '</p>' +
      '<button class="btn" id="again">' + (needsConfirmation ? 'Back to log in' : 'Continue to TrustLens') + '</button>' +
      '<p class="note">Your account is managed by Supabase Auth.</p></section>';
    document.getElementById('again').onclick = function () {
      if (needsConfirmation) show('login');
      else window.location.href = '/';
    };
  }
  function esc(s) { return String(s).replace(/[&<>\"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }

  function setErr(id, msg) {
    var f = document.getElementById('f-' + id), e = document.getElementById('e-' + id);
    if (!f) return true;
    f.classList.toggle('bad', !!msg);
    e.textContent = msg || '';
    var inp = document.getElementById(id);
    if (inp) inp.setAttribute('aria-invalid', msg ? 'true' : 'false');
    return !msg;
  }
  function score(v) {
    var s = 0;
    if (v.length >= 8) s++;
    if (/[a-z]/.test(v) && /[A-Z]/.test(v)) s++;
    if (/\d/.test(v)) s++;
    if (/[^A-Za-z0-9]/.test(v) || v.length >= 14) s++;
    return v.length === 0 ? 0 : Math.max(1, s);
  }
  var labels = ['Use 8+ characters with a mix of letters and numbers', 'Weak. Add more characters', 'Fair. Add numbers or capitals', 'Good', 'Strong'];

  function show(kind) {
    app.innerHTML = views[kind]();
    app.scrollTop = 0;
    tabs.login.setAttribute('aria-selected', kind === 'login');
    tabs.signup.setAttribute('aria-selected', kind === 'signup');
    var form = document.getElementById('form');
    var signup = kind === 'signup';
    app.querySelectorAll('[data-go]').forEach(function (a) { a.onclick = function (e) { e.preventDefault(); show(a.dataset.go); }; });
    app.querySelectorAll('.reveal').forEach(function (b) {
      b.onclick = function () {
        var i = document.getElementById(b.dataset.for), reveal = i.type === 'password';
        i.type = reveal ? 'text' : 'password';
        b.textContent = reveal ? 'Hide' : 'Show';
        b.setAttribute('aria-label', reveal ? 'Hide password' : 'Show password');
      };
    });
    var forgot = document.getElementById('forgot');
    if (forgot) forgot.onclick = function (e) {
      e.preventDefault();
      var notice = document.getElementById('notice');
      notice.textContent = 'Password reset is not connected yet. Ask the app owner to add that next.';
      notice.classList.add('on');
    };
    function checkEmail() { var v = document.getElementById('email').value.trim(); return setErr('email', !v ? 'Enter your email address.' : emailRe.test(v) ? '' : 'That email looks incomplete. Try name@example.com.'); }
    function checkPw() {
      var v = document.getElementById('password').value;
      if (signup) return setErr('password', !v ? 'Choose a password.' : v.length < 8 ? 'Use at least 8 characters.' : '');
      return setErr('password', v ? '' : 'Enter your password.');
    }
    function checkName() { return setErr('name', document.getElementById('name').value.trim() ? '' : 'Enter your name.'); }
    function checkTerms() { return setErr('terms', document.getElementById('terms').checked ? '' : 'Agree to the terms to continue.'); }
    document.getElementById('email').addEventListener('blur', function () { if (this.value) checkEmail(); });
    document.getElementById('email').addEventListener('input', function () { if (document.getElementById('f-email').classList.contains('bad')) checkEmail(); });
    var pwEl = document.getElementById('password');
    pwEl.addEventListener('input', function () {
      if (signup) {
        var s = score(pwEl.value);
        document.getElementById('meter').dataset.s = s;
        document.getElementById('strength').textContent = labels[s];
      }
      if (document.getElementById('f-password').classList.contains('bad')) checkPw();
    });
    if (signup) document.getElementById('terms').addEventListener('change', function () { if (this.checked) checkTerms(); });

    form.addEventListener('submit', async function (e) {
      e.preventDefault();
      var ok = true;
      if (signup) ok = checkName() && ok;
      ok = checkEmail() && ok;
      ok = checkPw() && ok;
      if (signup) ok = checkTerms() && ok;
      if (!ok) { var bad = form.querySelector('.bad input'); if (bad) bad.focus(); return; }
      var btn = document.getElementById('submit');
      var notice = document.getElementById('notice');
      btn.disabled = true;
      btn.innerHTML = '<span class="spin"></span>' + (signup ? 'Creating account' : 'Logging in');
      var name = signup ? document.getElementById('name').value.trim() : '';
      var email = document.getElementById('email').value.trim();
      var password = document.getElementById('password').value;
      try {
        var result;
        if (signup) {
          result = await supabase.auth.signUp({
            email: email,
            password: password,
            options: { data: { full_name: name }, emailRedirectTo: window.location.origin + '/auth/' }
          });
        } else {
          result = await supabase.auth.signInWithPassword({ email: email, password: password });
        }
        if (result.error) throw result.error;
        done(kind, name, email, signup && !result.data.session);
      } catch (error) {
        notice.textContent = error.message || 'Could not connect to Supabase. Check your settings and try again.';
        notice.classList.add('on');
        btn.disabled = false;
        btn.textContent = signup ? 'Create account' : 'Log in';
      }
    });
  }

  tabs.login.onclick = function () { show('login'); };
  tabs.signup.onclick = function () { show('signup'); };

  (async function initialize() {
    try {
      var config = window.TRUSTLENS_CONFIG || {};
      if (!config.supabaseUrl || !config.supabasePublishableKey) throw new Error('Supabase Auth is not configured.');
      supabase = createClient(config.supabaseUrl, config.supabasePublishableKey);
      show('login');
    } catch (error) {
      app.innerHTML = '<section class="screen"><div class="brand">' + head + '</div><h1>Auth setup needed</h1><p class="lede">' + esc(error.message) + '</p><p class="note">Check that frontend/config.js has supabaseUrl and supabasePublishableKey, then reload.</p></section>';
    }
  })();
})();
