from fastmcp import FastMCP, Context
from typing import Any, Dict, List, Optional
import os
import logging
import requests
import json
import sys

# Load environment variables FIRST
from dotenv import load_dotenv
load_dotenv()

# Import OAuth modules after environment is loaded
from oauth.google_auth import format_customer_id, get_headers_with_auto_token, execute_gaql

# Get environment variables
GOOGLE_ADS_DEVELOPER_TOKEN = os.environ.get("GOOGLE_ADS_DEVELOPER_TOKEN")
FACEBOOK_ACCESS_TOKEN = os.environ.get("FACEBOOK_ACCESS_TOKEN")

# API Versions from environment
GOOGLE_API_VERSION = os.environ.get("GOOGLE_API_VERSION", "v21")
FB_API_VERSION = os.environ.get("FB_API_VERSION", "v22.0")

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger('unified_ads_server')

mcp = FastMCP("Unified Ads Tools (Google & Facebook)")

# Server startup
logger.info("Starting Unified Ads MCP Server...")
logger.info(f"Google Ads: {'✓ Configured' if GOOGLE_ADS_DEVELOPER_TOKEN else '✗ Missing token'}")
logger.info(f"Facebook Ads: {'✓ Configured' if FACEBOOK_ACCESS_TOKEN else '✗ Missing token'}")
logger.info(f"Google API Version: {GOOGLE_API_VERSION}")
logger.info(f"Facebook API Version: {FB_API_VERSION}")

# ============================================================================
# GOOGLE ADS TOOLS
# ============================================================================

def get_customer_name(customer_id: str) -> str:
    """Retrieve descriptive_name for the given customer ID."""
    try:
        query = "SELECT customer.descriptive_name FROM customer"
        result = execute_gaql(customer_id, query)
        rows = result.get('results', [])
        if not rows:
            return "Name not available (no results)"
        customer = rows[0].get('customer', {})
        return customer.get('descriptiveName', "Name not available (missing field)")
    except Exception:
        return "Name not available (error)"

def is_manager_account(customer_id: str) -> bool:
    """Check if a customer account is a manager (MCC)."""
    try:
        query = "SELECT customer.manager FROM customer"
        result = execute_gaql(customer_id, query)
        rows = result.get('results', [])
        if not rows:
            return False
        return bool(rows[0].get('customer', {}).get('manager', False))
    except Exception:
        return False

def get_sub_accounts(manager_id: str) -> List[Dict[str, Any]]:
    """List sub-accounts under a manager account."""
    try:
        query = (
            "SELECT customer_client.id, customer_client.descriptive_name, "
            "customer_client.level, customer_client.manager "
            "FROM customer_client WHERE customer_client.level > 0"
        )
        result = execute_gaql(manager_id, query)
        rows = result.get('results', [])
        subs = []
        for row in rows:
            client = row.get('customerClient', {}) or row.get('customer_client', {})
            cid = format_customer_id(str(client.get('id', '')))
            subs.append({
                'id': cid,
                'name': client.get('descriptiveName', f"Sub-account {cid}"),
                'access_type': 'managed',
                'is_manager': bool(client.get('manager', False)),
                'parent_id': manager_id,
                'level': int(client.get('level', 0))
            })
        return subs
    except Exception:
        return []

@mcp.tool
def run_gaql(
    customer_id: str,
    query: str,
    manager_id: str = "",
    ctx: Context = None
) -> Dict[str, Any]:
    """Execute GAQL using the non-streaming search endpoint for consistent JSON parsing."""
    if ctx:
        ctx.info(f"Executing GAQL query for customer {customer_id}...")
        ctx.info(f"Query: {query}")

    if not GOOGLE_ADS_DEVELOPER_TOKEN:
        raise ValueError("Google Ads Developer Token is not set in environment variables.")

    try:
        # This will automatically trigger OAuth flow if needed
        result = execute_gaql(customer_id, query, manager_id)
        if ctx:
            ctx.info(f"GAQL query successful. Found {result['totalRows']} rows.")
        return result
    except Exception as e:
        if ctx:
            ctx.error(f"GAQL query failed: {str(e)}")
        raise

@mcp.tool
def list_accounts(ctx: Context = None) -> Dict[str, Any]:
    """List all accessible Google Ads accounts including nested sub-accounts."""
    if ctx:
        ctx.info("Checking credentials and preparing to list accounts...")

    if not GOOGLE_ADS_DEVELOPER_TOKEN:
        raise ValueError("Google Ads Developer Token is not set in environment variables.")

    try:
        # This will automatically trigger OAuth flow if needed
        headers = get_headers_with_auto_token()
        
        # Fetch top-level accessible customers
        url = f"https://googleads.googleapis.com/{GOOGLE_API_VERSION}/customers:listAccessibleCustomers"
        resp = requests.get(url, headers=headers)
        if not resp.ok:
            if ctx:
                ctx.error(f"Failed to list accessible accounts: {resp.status_code} {resp.reason}")
            raise Exception(
                f"Error listing accounts: {resp.status_code} {resp.reason} - {resp.text}"
            )
        data = resp.json()
        resource_names = data.get('resourceNames', [])
        if not resource_names:
            if ctx:
                ctx.info("No accessible Google Ads accounts found.")
            return {'accounts': [], 'message': 'No accessible accounts found.'}

        if ctx:
            ctx.info(f"Found {len(resource_names)} top-level accessible accounts. Fetching details...")

        accounts = []
        seen = set()
        for resource in resource_names:
            cid = resource.split('/')[-1]
            fid = format_customer_id(cid)
            name = get_customer_name(fid)
            manager = is_manager_account(fid)
            account = {
                'id': fid,
                'name': name,
                'access_type': 'direct',
                'is_manager': manager,
                'level': 0
            }
            accounts.append(account)
            seen.add(fid)
            # Include sub-accounts (and nested)
            if manager:
                subs = get_sub_accounts(fid)
                for sub in subs:
                    if sub['id'] not in seen:
                        accounts.append(sub)
                        seen.add(sub['id'])
                        # nested level
                        if sub['is_manager']:
                            nested = get_sub_accounts(sub['id'])
                            for n in nested:
                                if n['id'] not in seen:
                                    accounts.append(n)
                                    seen.add(n['id'])

        if ctx:
            ctx.info(f"Finished processing. Found a total of {len(accounts)} accounts.")

        return {
            'accounts': accounts,
            'total_accounts': len(accounts)
        }
    except Exception as e:
        if ctx:
            ctx.error(f"Error listing accounts: {str(e)}")
        raise

@mcp.tool
def run_keyword_planner(
    customer_id: str,
    keywords: List[str],
    manager_id: str = "",
    page_url: Optional[str] = None,
    start_year: Optional[int] = None,
    start_month: Optional[str] = None,
    end_year: Optional[int] = None,
    end_month: Optional[str] = None,
    ctx: Context = None
) -> Dict[str, Any]:
    """Generate keyword ideas using Google Ads KeywordPlanIdeaService.

    This tool allows you to generate keyword ideas based on seed keywords or a page URL. 
    You can specify targeting parameters such as language, location, and network to refine your keyword suggestions.

    Args:
        customer_id: The Google Ads customer ID (10 digits, no dashes)
        keywords: A list of seed keywords to generate ideas from
        manager_id: Manager ID if access type is 'managed'
        page_url: Optional page URL related to your business to generate ideas from
        start_year: Optional start year for historical data (defaults to previous year)
        start_month: Optional start month for historical data (defaults to JANUARY)
        end_year: Optional end year for historical data (defaults to current year)
        end_month: Optional end month for historical data (defaults to current month)

    Returns:
        A list of keyword ideas with associated metrics

    Note:
        - At least one of 'keywords' or 'page_url' must be provided
        - Ensure that the 'customer_id' is formatted as a string, even if it appears numeric
        - Valid months: JANUARY, FEBRUARY, MARCH, APRIL, MAY, JUNE, JULY, AUGUST, SEPTEMBER, OCTOBER, NOVEMBER, DECEMBER
    """
    if ctx:
        ctx.info(f"Generating keyword ideas for customer {customer_id}...")

    if not GOOGLE_ADS_DEVELOPER_TOKEN:
        raise ValueError("Google Ads Developer Token is not set in environment variables.")

    if not keywords and not page_url:
        raise ValueError("At least one of 'keywords' or 'page_url' must be provided")

    try:
        from datetime import datetime
        
        current_year = datetime.now().year
        current_month = datetime.now().strftime("%B").upper()
        previous_year = current_year - 1
        
        start_year_final = start_year if start_year is not None else previous_year
        start_month_final = start_month if start_month is not None else "JANUARY"
        end_year_final = end_year if end_year is not None else current_year
        end_month_final = end_month if end_month is not None else current_month
        
        formatted_customer_id = format_customer_id(customer_id)
        headers = get_headers_with_auto_token()
        
        url = f"https://googleads.googleapis.com/{GOOGLE_API_VERSION}/customers/{formatted_customer_id}:generateKeywordIdeas"
        
        request_body = {
            'language': 'languageConstants/1000',
            'geoTargetConstants': ['geoTargetConstants/2840'],
            'keywordPlanNetwork': 'GOOGLE_SEARCH',
            'historicalMetricsOptions': {
                'yearMonthRange': {
                    'start': {
                        'year': start_year_final,
                        'month': start_month_final
                    },
                    'end': {
                        'year': end_year_final,
                        'month': end_month_final
                    }
                }
            }
        }
        
        # Set the appropriate seed based on what's provided
        if (not keywords or len(keywords) == 0) and page_url:
            request_body['urlSeed'] = {'url': page_url}
        elif keywords and len(keywords) > 0 and not page_url:
            request_body['keywordSeed'] = {'keywords': keywords}
        elif keywords and len(keywords) > 0 and page_url:
            request_body['keywordAndUrlSeed'] = {
                'url': page_url,
                'keywords': keywords
            }
        
        response = requests.post(url, headers=headers, json=request_body)
        
        if not response.ok:
            error_text = response.text
            if ctx:
                ctx.error(f"Keyword planner request failed: {response.status_code} {response.reason}")
            raise Exception(f"Error executing request: {response.status_code} {response.reason} - {error_text}")
        
        results = response.json()
        
        if 'results' not in results or not results['results']:
            message = f"No keyword ideas found for the provided inputs.\n\nKeywords: {', '.join(keywords) if keywords else 'None'}\nPage URL: {page_url or 'None'}\nAccount: {formatted_customer_id}"
            if ctx:
                ctx.info(message)
            return {
                "message": message,
                "keywords": keywords or [],
                "page_url": page_url,
                "date_range": f"{start_month_final} {start_year_final} to {end_month_final} {end_year_final}"
            }
        
        # Format the results for better readability
        formatted_results = []
        for result in results['results']:
            keyword_idea = result.get('keywordIdeaMetrics', {})
            keyword_text = result.get('text', 'N/A')
            
            formatted_result = {
                'keyword': keyword_text,
                'avg_monthly_searches': keyword_idea.get('avgMonthlySearches', 'N/A'),
                'competition': keyword_idea.get('competition', 'N/A'),
                'competition_index': keyword_idea.get('competitionIndex', 'N/A'),
                'low_top_of_page_bid_micros': keyword_idea.get('lowTopOfPageBidMicros', 'N/A'),
                'high_top_of_page_bid_micros': keyword_idea.get('highTopOfPageBidMicros', 'N/A')
            }
            formatted_results.append(formatted_result)
        
        if ctx:
            ctx.info(f"Found {len(formatted_results)} keyword ideas.")
        
        return {
            "keyword_ideas": formatted_results,
            "total_ideas": len(formatted_results),
            "input_keywords": keywords or [],
            "input_page_url": page_url,
            "date_range": f"{start_month_final} {start_year_final} to {end_month_final} {end_year_final}"
        }
        
    except Exception as e:
        if ctx:
            ctx.error(f"An unexpected error occurred: {e}")
        raise

# ============================================================================
# FACEBOOK ADS TOOLS
# ============================================================================

FB_GRAPH_URL = f"https://graph.facebook.com/{FB_API_VERSION}"

def _get_fb_token() -> str:
    """Get Facebook access token from environment"""
    if not FACEBOOK_ACCESS_TOKEN:
        raise ValueError("FACEBOOK_ACCESS_TOKEN not set in environment variables")
    return FACEBOOK_ACCESS_TOKEN

def _fb_api_call(url: str, params: dict) -> Dict:
    """Make Facebook Graph API call with error handling"""
    try:
        response = requests.get(url, params=params, timeout=30)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Facebook API call failed: {str(e)}")
        return {"error": str(e), "url": url}

def _prepare_params(base_params: Dict[str, Any], **kwargs) -> Dict[str, Any]:
    """Adds optional parameters to a dictionary if they are not None. Handles JSON encoding."""
    params = base_params.copy()
    for key, value in kwargs.items():
        if value is not None:
            # Parameters that need JSON encoding
            if key in ['filtering', 'time_range', 'time_ranges', 'effective_status', 
                       'special_ad_categories', 'objective', 
                       'buyer_guarantee_agreement_status'] and isinstance(value, (list, dict)):
                params[key] = json.dumps(value)
            elif key == 'fields' and isinstance(value, list):
                 params[key] = ','.join(value)
            elif key == 'action_attribution_windows' and isinstance(value, list):
                 params[key] = ','.join(value)
            elif key == 'action_breakdowns' and isinstance(value, list):
                 params[key] = ','.join(value)
            elif key == 'breakdowns' and isinstance(value, list):
                 params[key] = ','.join(value)
            else:
                params[key] = value
    return params

def _fetch_node(node_id: str, **kwargs) -> Dict:
    """Helper to fetch a single object (node) by its ID."""
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{node_id}"
    params = _prepare_params({'access_token': access_token}, **kwargs)
    return _fb_api_call(url, params)

def _fetch_edge(parent_id: str, edge_name: str, **kwargs) -> Dict:
    """Helper to fetch a collection (edge) related to a parent object."""
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{parent_id}/{edge_name}"
    
    # Handle time parameters specifically for activities edge if needed
    time_params = {}
    if edge_name == 'activities':
        time_range = kwargs.pop('time_range', None)
        since = kwargs.pop('since', None)
        until = kwargs.pop('until', None)
        if time_range:
            time_params['time_range'] = time_range
        else:
            if since: time_params['since'] = since
            if until: time_params['until'] = until
            
    base_params = {'access_token': access_token}
    params = _prepare_params(base_params, **kwargs)
    params.update(_prepare_params({}, **time_params)) # Add specific time params

    return _fb_api_call(url, params)

def _build_insights_params(
    params: Dict[str, Any],
    fields: Optional[List[str]] = None,
    date_preset: Optional[str] = None,
    time_range: Optional[Dict[str, str]] = None,
    time_ranges: Optional[List[Dict[str, str]]] = None,
    time_increment: Optional[str] = None,
    level: Optional[str] = None,
    action_attribution_windows: Optional[List[str]] = None,
    action_breakdowns: Optional[List[str]] = None,
    action_report_time: Optional[str] = None,
    breakdowns: Optional[List[str]] = None,
    default_summary: bool = False,
    use_account_attribution_setting: bool = False,
    use_unified_attribution_setting: bool = True,
    filtering: Optional[List[dict]] = None,
    sort: Optional[str] = None,
    limit: Optional[int] = None,
    after: Optional[str] = None,
    before: Optional[str] = None,
    offset: Optional[int] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    locale: Optional[str] = None
) -> Dict[str, Any]:
    """Builds the common parameter dictionary for insights API calls."""
    
    # Use the generic parameter builder first
    params = _prepare_params(
        params,
        fields=fields,
        level=level,
        action_attribution_windows=action_attribution_windows,
        action_breakdowns=action_breakdowns,
        action_report_time=action_report_time,
        breakdowns=breakdowns,
        filtering=filtering,
        sort=sort,
        limit=limit,
        after=after,
        before=before,
        offset=offset,
        locale=locale
    )

    # Handle time parameters (specific logic for insights)
    time_params_provided = time_range or time_ranges or since or until
    if not time_params_provided and date_preset:
        params['date_preset'] = date_preset
    if time_range:
        params['time_range'] = json.dumps(time_range)
    if time_ranges:
        params['time_ranges'] = json.dumps(time_ranges)
    if time_increment and time_increment != 'all_days': # API default is all_days
        params['time_increment'] = time_increment
        
    # Time-based pagination (only if specific time range isn't set)
    if not time_range and not time_ranges:
        if since:
            params['since'] = since
        if until:
            params['until'] = until

    # Boolean flags need specific handling ('true'/'false' strings)
    if default_summary:
        params['default_summary'] = 'true'
    if use_account_attribution_setting:
        params['use_account_attribution_setting'] = 'true'
    # Only add unified if True (it defaults to False in API if omitted)
    if use_unified_attribution_setting:
        params['use_unified_attribution_setting'] = 'true'

    return params

# Facebook Account Tools
@mcp.tool
def fb_list_ad_accounts(ctx: Context = None) -> Dict:
    """List all Facebook ad accounts accessible with the current token"""
    if ctx:
        ctx.info("Fetching Facebook ad accounts...")
    
    token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/me"
    params = {
        'access_token': token,
        'fields': 'adaccounts{name,account_id,currency,account_status,amount_spent,balance}'
    }
    
    result = _fb_api_call(url, params)
    
    if ctx and 'adaccounts' in result:
        ctx.info(f"Found {len(result.get('adaccounts', {}).get('data', []))} Facebook ad accounts")
    
    return result

@mcp.tool
def fb_get_account_details(act_id: str, fields: Optional[List[str]] = None, ctx: Context = None) -> Dict:
    """Get detailed information about a Facebook ad account
    
    Args:
        act_id: Ad account ID (with or without 'act_' prefix)
        fields: List of fields to retrieve (optional)
    """
    if ctx:
        ctx.info(f"Fetching details for Facebook account {act_id}...")
    
    token = _get_fb_token()
    if not act_id.startswith('act_'):
        act_id = f'act_{act_id}'
    
    default_fields = ['name', 'account_id', 'currency', 'account_status', 'amount_spent', 
                     'balance', 'business_name', 'created_time', 'timezone_name']
    fields_str = ','.join(fields if fields else default_fields)
    
    url = f"{FB_GRAPH_URL}/{act_id}"
    params = {'access_token': token, 'fields': fields_str}
    
    return _fb_api_call(url, params)

# Facebook Campaign Tools
@mcp.tool
def fb_get_campaigns(
    act_id: str,
    fields: Optional[List[str]] = None,
    limit: int = 25,
    effective_status: Optional[List[str]] = None,
    ctx: Context = None
) -> Dict:
    """Get campaigns for a Facebook ad account
    
    Args:
        act_id: Ad account ID
        fields: Fields to retrieve
        limit: Number of results (default 25, max 100)
        effective_status: Filter by status (e.g., ['ACTIVE', 'PAUSED'])
    """
    if ctx:
        ctx.info(f"Fetching campaigns for account {act_id}...")
    
    token = _get_fb_token()
    if not act_id.startswith('act_'):
        act_id = f'act_{act_id}'
    
    default_fields = ['name', 'status', 'objective', 'daily_budget', 'lifetime_budget', 
                     'created_time', 'updated_time', 'spend_cap']
    fields_str = ','.join(fields if fields else default_fields)
    
    url = f"{FB_GRAPH_URL}/{act_id}/campaigns"
    params = {
        'access_token': token,
        'fields': fields_str,
        'limit': min(limit, 100)
    }
    
    if effective_status:
        params['effective_status'] = str(effective_status)
    
    result = _fb_api_call(url, params)
    
    if ctx and 'data' in result:
        ctx.info(f"Found {len(result['data'])} campaigns")
    
    return result

@mcp.tool
def fb_get_campaign_insights(
    campaign_id: str,
    date_preset: str = "last_30d",
    fields: Optional[List[str]] = None,
    ctx: Context = None
) -> Dict:
    """Get performance insights for a Facebook campaign
    
    Args:
        campaign_id: Campaign ID
        date_preset: Date range (last_7d, last_30d, this_month, lifetime, etc.)
        fields: Metrics to retrieve
    """
    if ctx:
        ctx.info(f"Fetching insights for campaign {campaign_id} ({date_preset})...")
    
    token = _get_fb_token()
    default_fields = ['impressions', 'clicks', 'spend', 'cpc', 'cpm', 'ctr', 
                     'reach', 'frequency', 'actions', 'conversions']
    fields_str = ','.join(fields if fields else default_fields)
    
    url = f"{FB_GRAPH_URL}/{campaign_id}/insights"
    params = {
        'access_token': token,
        'fields': fields_str,
        'date_preset': date_preset
    }
    
    result = _fb_api_call(url, params)
    
    if ctx and 'data' in result:
        ctx.info(f"Retrieved insights data")
    
    return result

# Facebook Ad Set Tools
@mcp.tool
def fb_get_adsets(
    act_id: str,
    fields: Optional[List[str]] = None,
    limit: int = 25,
    ctx: Context = None
) -> Dict:
    """Get ad sets for a Facebook ad account
    
    Args:
        act_id: Ad account ID
        fields: Fields to retrieve
        limit: Number of results
    """
    if ctx:
        ctx.info(f"Fetching ad sets for account {act_id}...")
    
    token = _get_fb_token()
    if not act_id.startswith('act_'):
        act_id = f'act_{act_id}'
    
    default_fields = ['name', 'status', 'daily_budget', 'lifetime_budget', 
                     'campaign_id', 'targeting', 'optimization_goal']
    fields_str = ','.join(fields if fields else default_fields)
    
    url = f"{FB_GRAPH_URL}/{act_id}/adsets"
    params = {
        'access_token': token,
        'fields': fields_str,
        'limit': min(limit, 100)
    }
    
    result = _fb_api_call(url, params)
    
    if ctx and 'data' in result:
        ctx.info(f"Found {len(result['data'])} ad sets")
    
    return result

@mcp.tool
def fb_get_adset_insights(
    adset_id: str,
    date_preset: str = "last_30d",
    fields: Optional[List[str]] = None,
    ctx: Context = None
) -> Dict:
    """Get performance insights for a Facebook ad set
    
    Args:
        adset_id: Ad set ID
        date_preset: Date range
        fields: Metrics to retrieve
    """
    if ctx:
        ctx.info(f"Fetching insights for ad set {adset_id}...")
    
    token = _get_fb_token()
    default_fields = ['impressions', 'clicks', 'spend', 'cpc', 'cpm', 'ctr', 'reach']
    fields_str = ','.join(fields if fields else default_fields)
    
    url = f"{FB_GRAPH_URL}/{adset_id}/insights"
    params = {
        'access_token': token,
        'fields': fields_str,
        'date_preset': date_preset
    }
    
    return _fb_api_call(url, params)

# Facebook Ad Tools
@mcp.tool
def fb_get_ads(
    act_id: str,
    fields: Optional[List[str]] = None,
    limit: int = 25,
    ctx: Context = None
) -> Dict:
    """Get ads for a Facebook ad account
    
    Args:
        act_id: Ad account ID
        fields: Fields to retrieve
        limit: Number of results
    """
    if ctx:
        ctx.info(f"Fetching ads for account {act_id}...")
    
    token = _get_fb_token()
    if not act_id.startswith('act_'):
        act_id = f'act_{act_id}'
    
    default_fields = ['name', 'status', 'adset_id', 'campaign_id', 'creative', 
                     'effective_status', 'created_time']
    fields_str = ','.join(fields if fields else default_fields)
    
    url = f"{FB_GRAPH_URL}/{act_id}/ads"
    params = {
        'access_token': token,
        'fields': fields_str,
        'limit': min(limit, 100)
    }
    
    result = _fb_api_call(url, params)
    
    if ctx and 'data' in result:
        ctx.info(f"Found {len(result['data'])} ads")
    
    return result

# Facebook Insights Tools
@mcp.tool
def fb_get_adaccount_insights(
    act_id: str,
    fields: Optional[List[str]] = None,
    date_preset: str = 'last_30d',
    time_range: Optional[Dict[str, str]] = None,
    time_ranges: Optional[List[Dict[str, str]]] = None,
    time_increment: str = 'all_days',
    level: str = 'account',
    action_attribution_windows: Optional[List[str]] = None,
    action_breakdowns: Optional[List[str]] = None,
    action_report_time: Optional[str] = None,
    breakdowns: Optional[List[str]] = None,
    default_summary: bool = False,
    use_account_attribution_setting: bool = False,
    use_unified_attribution_setting: bool = True,
    filtering: Optional[List[dict]] = None,
    sort: Optional[str] = None,
    limit: Optional[int] = None,
    after: Optional[str] = None,
    before: Optional[str] = None,
    offset: Optional[int] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    locale: Optional[str] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves performance insights for a specified Facebook ad account."""
    if ctx:
        ctx.info(f"Fetching ad account insights for {act_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{act_id}/insights"
    params = {'access_token': access_token}

    params = _build_insights_params(
        params=params,
        fields=fields,
        date_preset=date_preset,
        time_range=time_range,
        time_ranges=time_ranges,
        time_increment=time_increment,
        level=level,
        action_attribution_windows=action_attribution_windows,
        action_breakdowns=action_breakdowns,
        action_report_time=action_report_time,
        breakdowns=breakdowns,
        default_summary=default_summary,
        use_account_attribution_setting=use_account_attribution_setting,
        use_unified_attribution_setting=use_unified_attribution_setting,
        filtering=filtering,
        sort=sort,
        limit=limit,
        after=after,
        before=before,
        offset=offset,
        since=since,
        until=until,
        locale=locale
    )

    return _fb_api_call(url, params)

@mcp.tool
def fb_fetch_pagination_url(url: str, ctx: Context = None) -> Dict:
    """Fetch data from a Facebook Graph API pagination URL
    
    Use this to get the next/previous page of results from an insights API call.
    
    Args:
        url: The complete pagination URL (e.g., from response['paging']['next'] or response['paging']['previous']).
             It includes the necessary token and parameters.
             
    Returns:
        The dictionary containing the next/previous page of results.
    """
    if ctx:
        ctx.info(f"Fetching pagination URL: {url}")
    
    # This function takes a full URL which already includes the access token,
    # so we don't use the _fb_api_call helper here.
    response = requests.get(url)
    response.raise_for_status()
    return response.json()

# Facebook Ad Creative Tools
@mcp.tool
def fb_get_ad_creative_by_id(
    creative_id: str, 
    fields: Optional[List[str]] = None,
    thumbnail_width: Optional[int] = None, 
    thumbnail_height: Optional[int] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves detailed information about a specific Facebook ad creative."""
    if ctx:
        ctx.info(f"Fetching ad creative {creative_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{creative_id}"
    params = {'access_token': access_token}
    
    # Add requested fields
    if fields:
        params['fields'] = ','.join(fields)
    
    # Add thumbnail dimensions if specified
    if thumbnail_width:
        params['thumbnail_width'] = thumbnail_width
    if thumbnail_height:
        params['thumbnail_height'] = thumbnail_height
    
    return _fb_api_call(url, params)

@mcp.tool
def fb_get_ad_creatives_by_ad_id(
    ad_id: str,
    fields: Optional[List[str]] = None,
    limit: Optional[int] = 25,
    after: Optional[str] = None,
    before: Optional[str] = None,
    date_format: Optional[str] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves the ad creatives associated with a specific Facebook ad."""
    if ctx:
        ctx.info(f"Fetching creatives for ad {ad_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{ad_id}/adcreatives"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if limit is not None:
        params['limit'] = limit
    
    if after:
        params['after'] = after
    
    if before:
        params['before'] = before
        
    if date_format:
        params['date_format'] = date_format
    
    return _fb_api_call(url, params)

# Facebook Ad Tools
@mcp.tool
def fb_get_ad_by_id(ad_id: str, fields: Optional[List[str]] = None, ctx: Context = None) -> Dict:
    """Retrieves detailed information about a specific Facebook ad by its ID."""
    if ctx:
        ctx.info(f"Fetching ad {ad_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{ad_id}"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    return _fb_api_call(url, params)

@mcp.tool
def fb_get_ads_by_adaccount(
    act_id: str,
    fields: Optional[List[str]] = None,
    filtering: Optional[List[dict]] = None,
    limit: Optional[int] = 25,
    after: Optional[str] = None,
    before: Optional[str] = None,
    date_preset: Optional[str] = None,
    time_range: Optional[Dict[str, str]] = None,
    updated_since: Optional[int] = None,
    effective_status: Optional[List[str]] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves ads from a specific Facebook ad account."""
    if ctx:
        ctx.info(f"Fetching ads for account {act_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{act_id}/ads"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if filtering:
        params['filtering'] = json.dumps(filtering)
    
    if limit is not None:
        params['limit'] = limit
    
    if after:
        params['after'] = after
    
    if before:
        params['before'] = before
    
    if date_preset:
        params['date_preset'] = date_preset
    
    if time_range:
        params['time_range'] = json.dumps(time_range)
    
    if updated_since:
        params['updated_since'] = updated_since
    
    if effective_status:
        params['effective_status'] = json.dumps(effective_status)
    
    return _fb_api_call(url, params)

@mcp.tool
def fb_get_ads_by_campaign(
    campaign_id: str,
    fields: Optional[List[str]] = None,
    filtering: Optional[List[dict]] = None,
    limit: Optional[int] = 25,
    after: Optional[str] = None,
    before: Optional[str] = None,
    effective_status: Optional[List[str]] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves ads associated with a specific Facebook campaign."""
    if ctx:
        ctx.info(f"Fetching ads for campaign {campaign_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{campaign_id}/ads"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if filtering:
        params['filtering'] = json.dumps(filtering)
    
    if limit is not None:
        params['limit'] = limit
    
    if after:
        params['after'] = after
    
    if before:
        params['before'] = before
    
    if effective_status:
        params['effective_status'] = json.dumps(effective_status)
    
    return _fb_api_call(url, params)

@mcp.tool
def fb_get_ads_by_adset(
    adset_id: str,
    fields: Optional[List[str]] = None,
    filtering: Optional[List[dict]] = None,
    limit: Optional[int] = 25,
    after: Optional[str] = None,
    before: Optional[str] = None,
    effective_status: Optional[List[str]] = None,
    date_format: Optional[str] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves ads associated with a specific Facebook ad set."""
    if ctx:
        ctx.info(f"Fetching ads for ad set {adset_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{adset_id}/ads"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if filtering:
        params['filtering'] = json.dumps(filtering)
    
    if limit is not None:
        params['limit'] = limit
    
    if after:
        params['after'] = after
    
    if before:
        params['before'] = before
    
    if effective_status:
        params['effective_status'] = json.dumps(effective_status)
        
    if date_format:
        params['date_format'] = date_format
    
    return _fb_api_call(url, params)

# Facebook Ad Set Tools
@mcp.tool
def fb_get_adset_by_id(adset_id: str, fields: Optional[List[str]] = None, ctx: Context = None) -> Dict:
    """Retrieves detailed information about a specific Facebook ad set by its ID."""
    if ctx:
        ctx.info(f"Fetching ad set {adset_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{adset_id}"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    return _fb_api_call(url, params)

@mcp.tool
def fb_get_adsets_by_ids(
    adset_ids: List[str],
    fields: Optional[List[str]] = None,
    date_format: Optional[str] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves detailed information about multiple Facebook ad sets by their IDs."""
    if ctx:
        ctx.info(f"Fetching {len(adset_ids)} ad sets...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/"
    params = {
        'access_token': access_token,
        'ids': ','.join(adset_ids)
    }
    
    if fields:
        params['fields'] = ','.join(fields)
        
    if date_format:
        params['date_format'] = date_format
    
    return _fb_api_call(url, params)

@mcp.tool
def fb_get_adsets_by_adaccount(
    act_id: str,
    fields: Optional[List[str]] = None,
    filtering: Optional[List[dict]] = None,
    limit: Optional[int] = 25,
    after: Optional[str] = None,
    before: Optional[str] = None,
    date_preset: Optional[str] = None,
    time_range: Optional[Dict[str, str]] = None,
    updated_since: Optional[int] = None,
    effective_status: Optional[List[str]] = None,
    date_format: Optional[str] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves ad sets from a specific Facebook ad account."""
    if ctx:
        ctx.info(f"Fetching ad sets for account {act_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{act_id}/adsets"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if filtering:
        params['filtering'] = json.dumps(filtering)
    
    if limit is not None:
        params['limit'] = limit
    
    if after:
        params['after'] = after
    
    if before:
        params['before'] = before
    
    if date_preset:
        params['date_preset'] = date_preset
    
    if time_range:
        params['time_range'] = json.dumps(time_range)
    
    if updated_since:
        params['updated_since'] = updated_since
    
    if effective_status:
        params['effective_status'] = json.dumps(effective_status)
        
    if date_format:
        params['date_format'] = date_format
    
    return _fb_api_call(url, params)

@mcp.tool
def fb_get_adsets_by_campaign(
    campaign_id: str,
    fields: Optional[List[str]] = None,
    filtering: Optional[List[dict]] = None,
    limit: Optional[int] = 25,
    after: Optional[str] = None,
    before: Optional[str] = None,
    effective_status: Optional[List[str]] = None,
    date_format: Optional[str] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves ad sets associated with a specific Facebook campaign."""
    if ctx:
        ctx.info(f"Fetching ad sets for campaign {campaign_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{campaign_id}/adsets"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if filtering:
        params['filtering'] = json.dumps(filtering)
    
    if limit is not None:
        params['limit'] = limit
    
    if after:
        params['after'] = after
    
    if before:
        params['before'] = before
    
    if effective_status:
        params['effective_status'] = json.dumps(effective_status)
        
    if date_format:
        params['date_format'] = date_format
    
    return _fb_api_call(url, params)

# Facebook Campaign Tools
@mcp.tool
def fb_get_campaign_by_id(
    campaign_id: str, 
    fields: Optional[List[str]] = None,
    date_format: Optional[str] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves detailed information about a specific Facebook ad campaign by its ID."""
    if ctx:
        ctx.info(f"Fetching campaign {campaign_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{campaign_id}"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if date_format:
        params['date_format'] = date_format
    
    return _fb_api_call(url, params)

@mcp.tool
def fb_get_campaigns_by_adaccount(
    act_id: str,
    fields: Optional[List[str]] = None,
    filtering: Optional[List[dict]] = None,
    limit: Optional[int] = 25,
    after: Optional[str] = None,
    before: Optional[str] = None,
    date_preset: Optional[str] = None,
    time_range: Optional[Dict[str, str]] = None,
    updated_since: Optional[int] = None,
    effective_status: Optional[List[str]] = None,
    is_completed: Optional[bool] = None,
    special_ad_categories: Optional[List[str]] = None,
    objective: Optional[List[str]] = None,
    buyer_guarantee_agreement_status: Optional[List[str]] = None,
    date_format: Optional[str] = None,
    include_drafts: Optional[bool] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves campaigns from a specific Facebook ad account."""
    if ctx:
        ctx.info(f"Fetching campaigns for account {act_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{act_id}/campaigns"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if filtering:
        params['filtering'] = json.dumps(filtering)
    
    if limit is not None:
        params['limit'] = limit
    
    if after:
        params['after'] = after
    
    if before:
        params['before'] = before
    
    if date_preset:
        params['date_preset'] = date_preset
    
    if time_range:
        params['time_range'] = json.dumps(time_range)
    
    if updated_since:
        params['updated_since'] = updated_since
    
    if effective_status:
        params['effective_status'] = json.dumps(effective_status)
    
    if is_completed is not None:
        params['is_completed'] = is_completed
    
    if special_ad_categories:
        params['special_ad_categories'] = json.dumps(special_ad_categories)
    
    if objective:
        params['objective'] = json.dumps(objective)
    
    if buyer_guarantee_agreement_status:
        params['buyer_guarantee_agreement_status'] = json.dumps(buyer_guarantee_agreement_status)
    
    if date_format:
        params['date_format'] = date_format
    
    if include_drafts is not None:
        params['include_drafts'] = include_drafts
    
    return _fb_api_call(url, params)

# Facebook Activity Tools
@mcp.tool
def fb_get_activities_by_adaccount(
    act_id: str,
    fields: Optional[List[str]] = None,
    limit: Optional[int] = None,
    after: Optional[str] = None,
    before: Optional[str] = None,
    time_range: Optional[Dict[str, str]] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves activities for a Facebook ad account."""
    if ctx:
        ctx.info(f"Fetching activities for account {act_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{act_id}/activities"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if limit is not None:
        params['limit'] = limit
    
    if after:
        params['after'] = after
    
    if before:
        params['before'] = before
    
    # time_range takes precedence over since/until
    if time_range:
        params['time_range'] = json.dumps(time_range)
    else:
        if since:
            params['since'] = since
        if until:
            params['until'] = until
    
    return _fb_api_call(url, params)

@mcp.tool
def fb_get_activities_by_adset(
    adset_id: str,
    fields: Optional[List[str]] = None,
    limit: Optional[int] = None,
    after: Optional[str] = None,
    before: Optional[str] = None,
    time_range: Optional[Dict[str, str]] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    ctx: Context = None
) -> Dict:
    """Retrieves activities for a Facebook ad set."""
    if ctx:
        ctx.info(f"Fetching activities for ad set {adset_id}...")
    
    access_token = _get_fb_token()
    url = f"{FB_GRAPH_URL}/{adset_id}/activities"
    params = {'access_token': access_token}
    
    if fields:
        params['fields'] = ','.join(fields)
    
    if limit is not None:
        params['limit'] = limit
    
    if after:
        params['after'] = after
    
    if before:
        params['before'] = before
    
    # time_range takes precedence over since/until
    if time_range:
        params['time_range'] = json.dumps(time_range)
    else:
        if since:
            params['since'] = since
        if until:
            params['until'] = until
    
    return _fb_api_call(url, params)

# ============================================================================
# RESOURCES
# ============================================================================

@mcp.resource("gaql://reference")
def gaql_reference() -> str:
    """Google Ads Query Language (GAQL) reference documentation."""
    return """Schema Format:    
                ## Basic Query Structure
                '''
                SELECT field1, field2, ... 
                FROM resource_type
                WHERE condition
                ORDER BY field [ASC|DESC]
                LIMIT n
                '''

                ## Common Field Types

                ### Resource Fields
                - campaign.id, campaign.name, campaign.status
                - ad_group.id, ad_group.name, ad_group.status
                - ad_group_ad.ad.id, ad_group_ad.ad.final_urls
                - ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type (for keyword_view)

                ### Metric Fields
                - metrics.impressions
                - metrics.clicks
                - metrics.cost_micros
                - metrics.conversions
                - metrics.conversions_value (direct conversion revenue - primary revenue metric)
                - metrics.ctr
                - metrics.average_cpc

                ### Segment Fields
                - segments.date
                - segments.device
                - segments.day_of_week

                ## Common WHERE Clauses

                ### Date Ranges
                - WHERE segments.date DURING LAST_7_DAYS
                - WHERE segments.date DURING LAST_30_DAYS
                - WHERE segments.date BETWEEN '2023-01-01' AND '2023-01-31'

                ### Filtering
                - WHERE campaign.status = 'ENABLED'
                - WHERE metrics.clicks > 100
                - WHERE campaign.name LIKE '%Brand%'
                - Use LIKE '%keyword%' instead of CONTAINS 'keyword' (CONTAINS not supported)

                EXAMPLE QUERIES:

                1. Basic campaign metrics:
                SELECT 
                campaign.id,
                campaign.name, 
                metrics.clicks, 
                metrics.impressions,
                metrics.cost_micros
                FROM campaign 
                WHERE segments.date DURING LAST_7_DAYS

                2. Ad group performance:
                SELECT 
                campaign.id,
                ad_group.name, 
                metrics.conversions, 
                metrics.cost_micros,
                campaign.name
                FROM ad_group 
                WHERE metrics.clicks > 100

                3. Keyword analysis (CORRECT field names):
                SELECT 
                campaign.id,
                ad_group_criterion.keyword.text, 
                ad_group_criterion.keyword.match_type,
                metrics.average_position, 
                metrics.ctr
                FROM keyword_view 
                WHERE segments.date DURING LAST_30_DAYS
                ORDER BY metrics.impressions DESC

                4. Get conversion data with revenue:
                SELECT
                campaign.id,
                campaign.name,
                metrics.conversions,
                metrics.conversions_value,
                metrics.all_conversions_value,
                metrics.cost_micros
                FROM campaign
                WHERE segments.date DURING LAST_30_DAYS

                IMPORTANT NOTES & COMMON ERRORS TO AVOID:

                ### Field Errors to Avoid:
                WRONG: campaign.campaign_budget.amount_micros
                CORRECT: campaign_budget.amount_micros (query from campaign_budget resource)

                WRONG: keyword.text, keyword.match_type  
                CORRECT: ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type

                ### Required Fields:
                - Always include campaign.id when querying ad_group, keyword_view, or other campaign-related resources
                - Some resources require specific reference fields in SELECT clause

                ### Revenue Metrics:
                - metrics.conversions_value = Direct conversion revenue (use for ROI calculations)
                - metrics.all_conversions_value = Total attributed revenue (includes view-through)

                ### String Matching:
                - Use LIKE '%keyword%' not CONTAINS 'keyword'
                - GAQL does not support CONTAINS operator

                NOTE:
                - Date ranges must be finite: LAST_7_DAYS, LAST_30_DAYS, or BETWEEN dates
                - Cannot use open-ended ranges like >= '2023-01-31'
                - Always include campaign.id when error messages request it."""

if __name__ == "__main__":
    import sys
    
    # Check command line arguments for transport mode
    if "--http" in sys.argv:
        logger.info("Starting with HTTP transport on http://127.0.0.1:8000/mcp")
        mcp.run(transport="streamable-http", host="127.0.0.1", port=8000, path="/mcp")
    else:
        # Default to STDIO for Claude Desktop compatibility
        logger.info("Starting with STDIO transport for Claude Desktop")
        mcp.run(transport="stdio")