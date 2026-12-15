"""The page the IRCO copy email button opens when the clipboard can't be used: the email's text, to copy by hand."""

from flask import Blueprint, render_template

bp = Blueprint("email", __name__)


@bp.get("/email", endpoint="page")
def copied_email():
    """Shows an email's text put in the address hash by the copy button, with a Copy button."""
    return render_template("email.html")
