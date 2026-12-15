

def test_resend_wording_is_plain_and_apologizes_first():
    from settings import Settings
    for topic in ("omb", "acquisition"):
        T = Settings(topic).text
        assert T["resend_prefix"] == "Updated: " and T["resend_note"].startswith("Sorry")
