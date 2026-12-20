from decimal import Decimal

PROFILES = {
    "DEVELOPMENT": {"transactions": 10_000, "scenarios": 10},
    "DEMONSTRATION": {"transactions": 100_000, "scenarios": 25},
    "STRESS": {"transactions": 1_000_000, "scenarios": 30},
}

INDIAN_LOCATIONS = [
    ("Mumbai", "Maharashtra", "400001"),
    ("Pune", "Maharashtra", "411001"),
    ("Bengaluru", "Karnataka", "560001"),
    ("New Delhi", "Delhi", "110001"),
    ("Chennai", "Tamil Nadu", "600001"),
    ("Hyderabad", "Telangana", "500001"),
    ("Ahmedabad", "Gujarat", "380001"),
    ("Kolkata", "West Bengal", "700001"),
    ("Noida", "Uttar Pradesh", "201301"),
    ("Jaipur", "Rajasthan", "302001"),
]

# Weighted roughly after NPCI/RBI digital payment share + e-commerce COD
PAYMENT_METHODS = [
    ("UPI", 68),
    ("DEBIT_CARD", 10),
    ("CREDIT_CARD", 9),
    ("NET_BANKING", 5),
    ("WALLET", 4),
    ("COD", 4),
]

GATEWAYS = ["IndiPay-SIM", "BharatGate-SIM", "RupeeFlow-SIM"]
PSP_BANKS = ["SuryaBank-SIM", "KaveriBank-SIM", "NarmadaPSP-SIM", "VindhyaAxis-SIM"]
CARRIERS = ["GatiExpress-SIM", "BharatPost-SIM", "VayuParcel-SIM"]

MERCHANT_TEMPLATES = [
    ("MRC-IND-01", "BharatiMart Retail Pvt Ltd (SYNTHETIC)", "27AABCS1429B1Z1", "GROCERY", "Maharashtra", "400001", Decimal("5.00")),
    ("MRC-IND-02", "Deccan Electronics LLP (SYNTHETIC)", "29AABCE2210C1Z5", "ELECTRONICS", "Karnataka", "560001", Decimal("18.00")),
    ("MRC-IND-03", "VastraHouse Apparel (SYNTHETIC)", "07AABCV3301D1Z8", "APPAREL", "Delhi", "110001", Decimal("12.00")),
    ("MRC-IND-04", "KisanFresh Organics (SYNTHETIC)", "36AABCK4490E1Z2", "FOOD", "Telangana", "500001", Decimal("5.00")),
    ("MRC-IND-05", "ArogyaCare Wellness (SYNTHETIC)", "33AABCA5512F1Z9", "PHARMA", "Tamil Nadu", "600001", Decimal("12.00")),
]
