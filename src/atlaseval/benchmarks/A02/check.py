from codec.encoder import encode
from codec.decoder import decode


def rejects(frame):
    try:
        decode(frame)
    except ValueError:
        return True
    return False


checks = {
    "encode": encode("界:a") == "5:界:a" and encode("") == "0:",
    "decode": decode("5:界:a") == "界:a" and decode("0:") == "",
    "invalid": all(rejects(x) for x in ("1:界", "1:", "-1:x", "01:a", " 1:a", "１:a", ":a", "+1:a", "0")),
    "round_trip": all(decode(encode(x)) == x for x in ("abc", "🍋", "", "x:y", "0:", "\n")),
}
