import pandas as pd

from utils import rows_to_json

# =====================================================================
# EDIT THIS SECTION when you switch data sources. Nothing below this
# section needs to change.
# =====================================================================

DATA_SOURCE_TYPE = "csv"                       # "csv", "excel", or "sql"
DATA_SOURCE_PATH = "data/qvira_products.csv"   # path to your csv/excel file
EXCEL_SHEET_NAME = "Sheet1"                    # only used if DATA_SOURCE_TYPE == "excel"

SQL_CONNECTION_STRING = ""                     # e.g. "postgresql://user:pass@host:5432/db"
SQL_QUERY = "SELECT * FROM products"           # only used if DATA_SOURCE_TYPE == "sql"

# =====================================================================


def load_data() -> pd.DataFrame:
    """Loads product data from whichever source is configured above."""
    if DATA_SOURCE_TYPE == "csv":
        return pd.read_csv(DATA_SOURCE_PATH)

    elif DATA_SOURCE_TYPE == "excel":
        return pd.read_excel(DATA_SOURCE_PATH, sheet_name=EXCEL_SHEET_NAME)

    elif DATA_SOURCE_TYPE == "sql":
        import sqlalchemy
        engine = sqlalchemy.create_engine(SQL_CONNECTION_STRING)
        return pd.read_sql(SQL_QUERY, engine)

    else:
        raise ValueError(f"Unknown DATA_SOURCE_TYPE: {DATA_SOURCE_TYPE!r}")


df = load_data()
print(df.head(5))
print(df.columns.to_list())

# product_id is required -- it's used as the unique product ID when building the
# vector DB, so new/changed products can be updated without duplicating existing ones.
if "product_id" not in df.columns:
    raise ValueError(
        "Data source is missing a 'product_id' column. This column is required as a "
        "unique product identifier -- every product must have one."
    )

df = df.replace('\xa0', ' ', regex=True)
df = df.fillna("Unknown")

try:
    rows_to_json(df)  # writes to data/products.json
except IOError as e:
    print(f"Error while writing json: {e}")
    exit(1)

print(f"Preprocessed {len(df)} products from source type: {DATA_SOURCE_TYPE}")