from osbench.checker import holds

Q5 = ["all", [["ids", ["CARD60216", "CARD35862"]],
              ["labeled", [["CARD60216", ["text", "SB7029842045"]]]],
              ["labeled", [["CARD35862", ["text", "SB7029842045"]]]]]]


def test_labeled_value_after_a_long_description_on_the_same_line():
    # A live Tapstate answer to bank-q5 on 2026-12-01: every fact is right, but the account id comes
    # about 100 characters after the card id, past the old 80-character window.
    answer = ("Karen Chan (CUST_0FE6E9CD) has 2 frozen cards, both linked to savings account SB7029842045:\n\n"
              "1. CARD60216 — DEBIT card (NETS), status: frozen, linked account: SB7029842045\n"
              "2. CARD35862 — CREDIT card (MASTERCARD), status: frozen, credit limit SGD 15,000.00, "
              "linked account: SB7029842045")
    assert holds(Q5, answer)


def test_labeled_value_on_another_line_still_does_not_count():
    answer = "CARD60216 and CARD35862 are frozen.\nThe customer's account is SB7029842045."
    assert not holds(Q5, answer)


def test_labeled_value_after_the_next_label_still_does_not_count():
    spec = ["labeled", [["A1", ["count", 5]], ["B2", ["count", 7]]]]
    assert not holds(spec, "A1 is unknown, B2 is 5 and 7")
