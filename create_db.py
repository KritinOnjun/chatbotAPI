from langchain_community.document_loaders import JSONLoader
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_chroma import Chroma

from utils import metadata_func

EMBED_MODEL = "models/gemini-embedding-001"
PRODUCTS_PATH = "./data/products.json"
DB_PATH = "./data/chroma_db"


def rebuild_vector_db() -> dict:
    """
    Re-embed every product in products.json and sync it into Chroma: products
    still present are updated in place (stable IDs from product_id), products
    no longer in the file are removed from the vector store, and new ones are
    added. Callable from the CLI (below) or from api.py's admin rebuild route.
    """
    loader = JSONLoader(
        file_path=PRODUCTS_PATH,
        jq_schema=".[]",
        content_key="description",
        metadata_func=metadata_func,
    )
    docs = loader.load()
    ids = [str(doc.metadata["product_id"]) for doc in docs]

    embeddings = GoogleGenerativeAIEmbeddings(model=EMBED_MODEL, task_type="retrieval_document")
    vector_store = Chroma(
        collection_name="products",
        embedding_function=embeddings,
        persist_directory=DB_PATH,
    )

    # Drop anything in the store that's no longer in products.json (deleted products).
    all_existing = vector_store.get()
    all_existing_ids = all_existing["ids"] if all_existing and all_existing.get("ids") else []
    incoming_ids = set(ids)
    stale_ids = [i for i in all_existing_ids if i not in incoming_ids]
    if stale_ids:
        vector_store.delete(ids=stale_ids)

    # Remove any existing entries that share an ID with the incoming batch, so
    # updated products get replaced rather than duplicated. New products (new
    # IDs) are unaffected by this step.
    existing = vector_store.get(ids=ids)
    existing_ids = existing["ids"] if existing and existing.get("ids") else []
    if existing_ids:
        vector_store.delete(ids=existing_ids)

    vector_store.add_documents(docs, ids=ids)

    return {
        "total": len(docs),
        "updated": len(existing_ids),
        "new": len(docs) - len(existing_ids),
        "removed": len(stale_ids),
    }


if __name__ == "__main__":
    result = rebuild_vector_db()
    print(
        f"Vector DB updated: {result['total']} products embedded "
        f"({result['updated']} updated, {result['new']} new, {result['removed']} removed)."
    )
