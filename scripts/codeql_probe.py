"""Scratch probe for the CodeQL alerts gate: a password written to the log in clear text. Never merged."""

import logging


def sign_in(user, password):
    logging.info("signing in %s with password %s", user, password)
