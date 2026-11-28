from riskgate.sources import nfip, nri, storms


def test_storm_damage_parsing():
    assert storms._damage("10.00K") == 10_000
    assert storms._damage("1.5M") == 1_500_000
    assert storms._damage("") is None and storms._damage("bad") is None


def test_storm_file_lookup_takes_latest_republish():
    listing = ("StormEvents_details-ftp_v1.0_d2020_c20240620.csv.gz "
               "StormEvents_details-ftp_v1.0_d2020_c20250401.csv.gz "
               "StormEvents_details-ftp_v1.0_d2021_c20250401.csv.gz")
    assert storms._file_for(2020, listing).endswith("c20250401.csv.gz")


def test_nfip_row_is_defensive():
    row = nfip._row({"id": "abc", "state": "NC", "yearOfLoss": "2018", "latitude": "35.2", "longitude": "-78.9",
                     "censusBlockGroupFips": 371830523011, "amountPaidOnBuildingClaim": "1200.5"})
    assert row["bg_fips"] == "371830523011" and row["paid_contents"] is None
    assert row["geom"] == "POINT(-78.9 35.2)"
    assert nfip._row({"id": 1})["geom"] is None


def test_nri_accepts_old_and_new_column_names():
    assert nri._pick({"RFLD_EALT": "12.5"}, "IFLD_EALT", "RFLD_EALT") == 12.5
    assert nri._pick({"IFLD_EALT": "7"}, "IFLD_EALT", "RFLD_EALT") == 7.0
    assert nri._pick({"CFLD_EALT": ""}, "CFLD_EALT") is None   # blank coastal = no exposure, not zero
