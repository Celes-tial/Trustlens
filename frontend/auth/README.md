# TrustLens login and sign-up

This page uses Supabase Auth from the combined TrustLens app. The server provides the project URL and publishable key from `.env`; the server-side secret key is never sent to the browser.

Run the app from its `app` folder with `python server.py`, then visit `http://localhost:8765/auth/`. Add that exact URL to Supabase Authentication → URL Configuration → Redirect URLs for email confirmation.

Supabase Auth stores the user accounts. Investigation records remain in the separate `investigations` table and are not yet limited by user.
