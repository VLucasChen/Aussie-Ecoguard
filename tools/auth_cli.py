"""Command-line client for Aussie EcoGuard: the sign-in flow and every API, before the web UI exists.

Run it in AWS CloudShell:

    pip install -r tools/requirements.txt
    python tools/auth_cli.py configure --stack ecoguard-dev [--search-url https://...run.app]
    python tools/auth_cli.py signup --email you@example.com --first Ada --last Lee
    python tools/auth_cli.py signin --email you@example.com      # temporary password, then a new one
    python tools/auth_cli.py verify-email                          # code sent to your inbox
    python tools/auth_cli.py me                                    # protected AWS route
    python tools/auth_cli.py gcp-whoami                            # Cognito token checked by Google Cloud
    python tools/auth_cli.py upload fox.jpg                        # then: tags '{"fox": 1}'
    python tools/auth_cli.py chat "show me all photos of foxes spotted yesterday"
    python tools/auth_cli.py signout

Run "python tools/auth_cli.py -h" for the query, tag, delete, search and lost-pet commands.

Settings live in ~/.ecoguard/config.json and tokens in ~/.ecoguard/session.json (owner-only).
"""
import argparse
import getpass
import hashlib
import json
import mimetypes
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

import boto3

HOME = pathlib.Path(os.environ.get("ECOGUARD_HOME", pathlib.Path.home() / ".ecoguard"))
CONFIG_FILE = HOME / "config.json"
SESSION_FILE = HOME / "session.json"


# ------------------------------------------------------------------ local files
def _write_private(path, data):
    HOME.mkdir(mode=0o700, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))
    path.chmod(0o600)


def load_config():
    if not CONFIG_FILE.exists():
        sys.exit("Not configured. Run: python tools/auth_cli.py configure --stack <stack name>")
    return json.loads(CONFIG_FILE.read_text())


def save_session(tokens):
    _write_private(SESSION_FILE, tokens)


def load_session():
    if not SESSION_FILE.exists():
        sys.exit("Not signed in. Run: python tools/auth_cli.py signin --email <email>")
    return json.loads(SESSION_FILE.read_text())


# ------------------------------------------------------------------ helpers
def cognito_client(config):
    return boto3.client("cognito-idp", region_name=config["region"])


def http_json(method, url, token=None, body=None, bearer=False):
    """Send a JSON request and return (status, parsed body).

    API Gateway's Cognito authorizer takes the raw ID token; the Cloud Run services
    expect the standard "Bearer <token>".
    """
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}" if bearer else token
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as err:
        raw = err.read()
        try:
            return err.code, json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return err.code, {"message": raw.decode(errors="replace")}


def show(status, body):
    print(f"HTTP {status}")
    print(json.dumps(body, indent=2))


def ask_new_password():
    while True:
        new = getpass.getpass("Choose a new password (8+ chars, upper, lower, number): ")
        if new == getpass.getpass("Repeat the new password: "):
            return new
        print("Passwords do not match, try again.")


def refresh_tokens(config, session):
    """Get fresh ID and access tokens (e.g. after verifying the email, so the ID token says so)."""
    result = cognito_client(config).initiate_auth(
        ClientId=config["clientId"], AuthFlow="REFRESH_TOKEN_AUTH",
        AuthParameters={"REFRESH_TOKEN": session["refreshToken"]})["AuthenticationResult"]
    session.update(idToken=result["IdToken"], accessToken=result["AccessToken"])
    save_session(session)
    return session


# ------------------------------------------------------------------ commands
def cmd_configure(args):
    outputs = boto3.client("cloudformation", region_name=args.region).describe_stacks(
        StackName=args.stack)["Stacks"][0]["Outputs"]
    values = {o["OutputKey"]: o["OutputValue"] for o in outputs}
    config = {"region": args.region, "apiUrl": values["ApiUrl"], "userPoolId": values["UserPoolId"],
              "clientId": values["UserPoolClientId"], "searchUrl": args.search_url}
    _write_private(CONFIG_FILE, config)
    print(json.dumps(config, indent=2))


def cmd_signup(args):
    config = load_config()
    show(*http_json("POST", f"{config['apiUrl']}/signup",
                    body={"email": args.email, "firstName": args.first, "lastName": args.last}))


def cmd_signin(args):
    from pycognito import Cognito
    from pycognito.exceptions import ForceChangePasswordException

    config = load_config()
    user = Cognito(config["userPoolId"], config["clientId"], user_pool_region=config["region"],
                   username=args.email)
    password = getpass.getpass("Password (the temporary one on first sign-in): ")
    try:
        user.authenticate(password=password)
    except ForceChangePasswordException:
        print("First sign-in: Cognito requires you to replace the temporary password.")
        user.new_password_challenge(password=password, new_password=ask_new_password())
    save_session({"email": args.email, "idToken": user.id_token, "accessToken": user.access_token,
                  "refreshToken": user.refresh_token})
    print("Signed in. Tokens saved to", SESSION_FILE)


def cmd_verify_email(args):
    config, session = load_config(), load_session()
    client = cognito_client(config)
    client.get_user_attribute_verification_code(AccessToken=session["accessToken"], AttributeName="email")
    code = input(f"Enter the verification code sent to {session['email']}: ").strip()
    client.verify_user_attribute(AccessToken=session["accessToken"], AttributeName="email", Code=code)
    refresh_tokens(config, session)
    print("Email verified.")


def cmd_me(args):
    config, session = load_config(), load_session()
    show(*http_json("GET", f"{config['apiUrl']}/me", token=session["idToken"]))


def cmd_gcp_whoami(args):
    config, session = load_config(), load_session()
    if not config.get("searchUrl"):
        sys.exit("No search URL configured. Re-run configure with --search-url.")
    show(*http_json("GET", f"{config['searchUrl']}/whoami", token=session["idToken"], bearer=True))


def cmd_signout(args):
    config, session = load_config(), load_session()
    # Revokes the refresh token; ID and access tokens expire within 15 minutes.
    cognito_client(config).global_sign_out(AccessToken=session["accessToken"])
    SESSION_FILE.unlink()
    print("Signed out.")


def cmd_forgot_password(args):
    config = load_config()
    client = cognito_client(config)
    client.forgot_password(ClientId=config["clientId"], Username=args.email)
    code = input("Enter the reset code from your email: ").strip()
    client.confirm_forgot_password(ClientId=config["clientId"], Username=args.email,
                                   ConfirmationCode=code, Password=ask_new_password())
    print("Password reset. Sign in with the new password.")


def aws(method, path, body=None):
    config, session = load_config(), load_session()
    show(*http_json(method, f"{config['apiUrl']}{path}", token=session["idToken"], body=body))


def search_service(path, file_path, form=None):
    """Multipart upload to the Google Cloud search service; the file is not stored there."""
    import requests   # installed with pycognito
    config, session = load_config(), load_session()
    if not config.get("searchUrl"):
        sys.exit("No search URL configured. Re-run configure with --search-url.")
    path_obj = pathlib.Path(file_path)
    content_type = mimetypes.guess_type(path_obj.name)[0] or "application/octet-stream"
    with path_obj.open("rb") as f:
        response = requests.post(f"{config['searchUrl']}{path}", files={"file": (path_obj.name, f, content_type)},
                                 data=form or {}, headers={"Authorization": f"Bearer {session['idToken']}"},
                                 timeout=600)
    try:
        body = response.json()
    except ValueError:
        body = {"message": response.text}
    show(response.status_code, body)


def cmd_upload(args):
    path = pathlib.Path(args.file)
    data = path.read_bytes()
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    config, session = load_config(), load_session()
    body = {"sha256": hashlib.sha256(data).hexdigest(), "contentType": content_type, "size": len(data),
            "fileName": path.name, "visibility": "private" if args.private else "public"}
    status, answer = http_json("POST", f"{config['apiUrl']}/uploads", token=session["idToken"], body=body)
    if status != 201:
        show(status, answer)
        return
    request = urllib.request.Request(answer["uploadUrl"], data=data, method="PUT", headers=answer["headers"])
    with urllib.request.urlopen(request, timeout=300) as response:
        print(f"Uploaded {path.name} (HTTP {response.status}); tagging runs in the background.")
    print(json.dumps({"fileUrl": answer["fileUrl"], "sha256": body["sha256"]}, indent=2))


def cmd_tags(args):
    aws("POST", "/query/tags", json.loads(args.query))


def cmd_species(args):
    aws("GET", "/query/species?" + urllib.parse.urlencode([("name", n) for n in args.names]))


def cmd_thumbnail(args):
    aws("GET", "/query/thumbnail?" + urllib.parse.urlencode({"url": args.url}))


def cmd_edit_tags(args):
    aws("POST", "/tags", {"url": args.urls, "tags": args.tags, "operation": args.operation})


def cmd_delete(args):
    aws("POST", "/files/delete", {"urls": args.urls})


def cmd_lost_pet(args):
    body = {k: v for k, v in {"species": args.species, "colour": args.colour, "breed": args.breed}.items() if v}
    aws("POST", "/query/lost-pet", {**body, "days": args.days})


def cmd_subscribe(args):
    aws("POST", "/subscriptions", {"species": args.species})


def cmd_chat(args):
    aws("POST", "/chat", {"message": args.message})


def cmd_search_file(args):
    search_service("/search/by-file", args.file)


def cmd_lost_pet_photo(args):
    search_service("/search/lost-pet", args.file, {"days": str(args.days)})


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("configure", help="read settings from the deployed CloudFormation stack")
    p.add_argument("--stack", required=True)
    p.add_argument("--region", default="ap-southeast-2")
    p.add_argument("--search-url", default="", help="Cloud Run URL of the search service")
    p.set_defaults(func=cmd_configure)

    p = sub.add_parser("signup", help="create an account (Cognito emails a temporary password)")
    p.add_argument("--email", required=True)
    p.add_argument("--first", required=True)
    p.add_argument("--last", required=True)
    p.set_defaults(func=cmd_signup)

    p = sub.add_parser("signin", help="sign in; replaces the temporary password on first sign-in")
    p.add_argument("--email", required=True)
    p.set_defaults(func=cmd_signin)

    p = sub.add_parser("forgot-password", help="reset a forgotten password by email code")
    p.add_argument("--email", required=True)
    p.set_defaults(func=cmd_forgot_password)

    for name, func, text in [("verify-email", cmd_verify_email, "verify your email with a code"),
                             ("me", cmd_me, "call the protected AWS route GET /me"),
                             ("gcp-whoami", cmd_gcp_whoami, "call Google Cloud with your Cognito token"),
                             ("signout", cmd_signout, "sign out everywhere")]:
        sub.add_parser(name, help=text).set_defaults(func=func)

    p = sub.add_parser("upload", help="upload an image or video (duplicates are refused)")
    p.add_argument("file")
    p.add_argument("--private", action="store_true", help="keep it out of the lost-pet search")
    p.set_defaults(func=cmd_upload)
    p = sub.add_parser("tags", help="""files with at least these counts, e.g. '{"fox": 2}' or '["cat"]'""")
    p.add_argument("query")
    p.set_defaults(func=cmd_tags)
    p = sub.add_parser("species", help="files containing all of these species")
    p.add_argument("names", nargs="+")
    p.set_defaults(func=cmd_species)
    p = sub.add_parser("thumbnail", help="full-size file for a thumbnail URL")
    p.add_argument("url")
    p.set_defaults(func=cmd_thumbnail)
    p = sub.add_parser("edit-tags", help='add (1) or remove (0) tags on files, e.g. --tags "fox,2" rabbit')
    p.add_argument("--urls", nargs="+", required=True)
    p.add_argument("--tags", nargs="+", required=True)
    p.add_argument("--operation", type=int, choices=[0, 1], required=True)
    p.set_defaults(func=cmd_edit_tags)
    p = sub.add_parser("delete", help="delete files, thumbnails and their records")
    p.add_argument("urls", nargs="+")
    p.set_defaults(func=cmd_delete)
    p = sub.add_parser("lost-pet", help="recent public sightings of a pet described in words")
    p.add_argument("--species", choices=["cat", "dog"])
    p.add_argument("--colour")
    p.add_argument("--breed")
    p.add_argument("--days", type=int, default=30)
    p.set_defaults(func=cmd_lost_pet)
    p = sub.add_parser("lost-pet-photo", help="recent public sightings that look like the pet in a photo")
    p.add_argument("file")
    p.add_argument("--days", type=int, default=30)
    p.set_defaults(func=cmd_lost_pet_photo)
    p = sub.add_parser("search-file", help="files with the same species as an image or video (not stored)")
    p.add_argument("file")
    p.set_defaults(func=cmd_search_file)
    p = sub.add_parser("subscribe", help="e-mail alerts for these species (none: unsubscribe)")
    p.add_argument("species", nargs="*")
    p.set_defaults(func=cmd_subscribe)
    p = sub.add_parser("chat", help="ask the chatbot")
    p.add_argument("message")
    p.set_defaults(func=cmd_chat)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
