"""Addresses and limits for BNB Smart Chain mainnet.

The live tests read each contract back from the chain, so a typing mistake here cannot go unnoticed.
"""

CHAIN_ID = 56
DEFAULT_RPC = 'https://bsc-dataseed.bnbchain.org'

# A BNB Smart Chain node simulates at most this many blocks past the block it starts from.
NODE_BLOCK_LIMIT = 256

WBNB = '0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c'
USDT = '0x55d398326f99059ff775485246999027b3197955'
USDC = '0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d'
USD1 = '0x8d0d000ee44948fc98c9b98a4fa4921476f08b0d'

# Tokens a pool can be priced in. All of them use 18 decimals on this chain (USDT and USDC use 6 on many others).
STABLES = (USDT, USDC, USD1)
QUOTES = (WBNB, *STABLES)
SYMBOLS = {WBNB: 'WBNB', USDT: 'USDT', USDC: 'USDC', USD1: 'USD1'}

V2_FACTORY = '0xca143ce32fe78f1f7019d7d551a6402fc5350c73'
V2_ROUTER = '0x10ed43c718714eb63d5aa57b78b54704e256024e'
V3_FACTORY = '0x0bfbcf9fa4f9c56b0f40a671ad40e0805a091865'
V3_ROUTER = '0x1b81d678ffb9c0263b24a97847620c99d213eb14'
V3_FEES = (100, 500, 2500, 10000)
