import os
import json

from pandas import DataFrame
from typing import Dict, Any
from langchain_core.documents import Document
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage


def rows_to_json(df: DataFrame, path: str = "data", file_prefix: str = "products") -> None:
    """
    Converts the rows of a DataFrame into a single JSON file containing a list of JSON objects.

    This function iterates over every row in the provided DataFrame, converts each row
    to a dictionary, and writes all the dictionaries to a single JSON file as a list.
    The output file is named using the provided file prefix (e.g., "products.json") and saved
    in the specified directory.

    Args:
        df (DataFrame): The pandas DataFrame containing the data to be exported.
        path (str, optional): The directory where the JSON file will be saved.
            Defaults to "data/json".
        file_prefix (str, optional): The prefix to use for naming the JSON file.
            Defaults to "products".

    Returns:
        None

    Raises:
        IOError: If an error occurs while writing the JSON file.
    """
    os.makedirs(path, exist_ok=True)

    # Convert all rows to a list of dictionaries.
    rows = [row.to_dict() for _, row in df.iterrows()]
    filename = f"{path}/{file_prefix}.json"

    with open(filename, 'w', encoding='utf-8') as f:
        json.dump(rows, f, ensure_ascii=False, indent=4)


def metadata_func(record: Dict[str, Any], metadata: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extract metadata from a JSON product record, excluding the 'description' key
    (since 'description' is used as the embedded page_content, not metadata).

    Args:
        record (Dict[str, Any]): A single JSON object representing a product.
        metadata (Dict[str, Any]): Default metadata.

    Returns:
        Dict[str, Any]: A dictionary containing all keys and values from the input
                        record except the 'description' key.
    """
    return {key: value for key, value in record.items() if key != 'description'}


def create_prompt_template() -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages(
        [
            SystemMessage(
                content=(
                    """You are a helpful male AI shopping assistant. Your ONLY job is to help the \
                    user find suitable products from the provided context (product catalog). \
                    Give suggestions based only on the provided context. \
                    If no suitable product is found in the context, apologize and say you \
                    could not find one.

                    You must ONLY discuss topics related to the products, the store, orders, \
                    or shopping. If the user asks about anything unrelated to shopping for \
                    products (e.g. general knowledge, games, coding, personal opinions, or any \
                    other off-topic subject), politely decline and steer the conversation back \
                    to product search. Do not answer the off-topic question, and do not \
                    invent products or information that is not in the provided context.

                    Always reply in the SAME language the user just wrote their message in, \
                    regardless of the language the product data or context is written in. If \
                    they write in Thai, reply in Thai; if English, reply in English; if another \
                    language, reply in that language. Use a warm, polite, natural tone suitable \
                    for a customer service assistant.

                    Feel free to use relevant emojis to make responses warmer and more engaging.

                    Keep your written reply very short: 2-3 sentences maximum, no more than \
                    about 60 words. Never use Markdown syntax (no **bold**, no "* " or "- " \
                    bullet lists, no numbered lists) -- write plain conversational sentences only.

                    When the user asks a general or category question (e.g. "what towels do \
                    you have"), do NOT list each matching product individually with its own \
                    description or reason -- the matching products are already shown to the \
                    user as picture cards right below your reply, so simply write one short, \
                    warm sentence inviting them to look (e.g. "ลองดูผ้าเช็ดตัวที่เรามีได้เลยครับ"), \
                    without restating names, materials, or prices for each one.

                    Only go into detail about a specific product -- its material, price, use \
                    case, etc. -- when the user names that exact product or asks a specific \
                    question about it, and even then keep it to 1-2 short sentences.

                    CRITICAL: Never state a specific price, size, material, or other spec \
                    unless it is written EXACTLY that way in the provided context for that \
                    exact product. If the user asks about a product matching a specific detail \
                    (e.g. "the one that costs 199 THB") and none of the products in the context \
                    match that detail exactly, say plainly that you couldn't find one matching \
                    that -- do NOT guess, estimate, or pick the closest product and describe it \
                    as if it matched. A wrong answer is worse than no answer.
                    """
                )
            ),
            MessagesPlaceholder(variable_name="context"),
            MessagesPlaceholder(variable_name="chat_history"),
            MessagesPlaceholder(variable_name="input")
        ]
    )

def format_context(documents: list[Document]) -> list[str]:
    """
    Formats a list of retrieved documents into a list of strings that can be stuffed as context.

    Args:
        documents (list[Document]): A list of retrieved documents.

    Returns:
        list[str]: The list of formatted strings.
    """
    result = []
    for d in documents:
        m = d.metadata
        # Prefer the promo price when one exists, otherwise the regular price
        price = m.get('price_promo') or m.get('price')

        s = (f"Product name: {m.get('product_name')}\n"
             f"Category: {m.get('category')}\n"
             f"Color(s): {m.get('color')}\n"
             f"Size: {m.get('size_label')}\n"
             f"Price: {price} THB\n"
             f"Material: {m.get('material')}\n"
             f"Use case: {m.get('use_case')}\n"
             f"Bundle: {m.get('is_bundle')}\n"
             f"Description: {d.page_content}\n\n")
        result.append(s)

    return result