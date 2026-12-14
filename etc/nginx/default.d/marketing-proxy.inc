# Fetches $marketing_object from the marketing bucket for the locations in marketing.conf, which set it and
# $marketing_cache (the Cache-Control to send) before including this.

resolver 169.254.169.253 valid=60s ipv6=off;
resolver_timeout 2s;

proxy_pass https://$marketing_bucket_host$marketing_object;
proxy_http_version 1.1;
proxy_ssl_server_name on;
proxy_ssl_name $marketing_bucket_host;
proxy_ssl_protocols TLSv1.2 TLSv1.3;
proxy_connect_timeout 5s;
proxy_send_timeout 15s;
proxy_read_timeout 15s;

# Only what S3 needs: never the visitor's cookies, credentials or body.
proxy_pass_request_headers off;
proxy_pass_request_body off;
proxy_set_header Host $marketing_bucket_host;
proxy_set_header Connection "";
proxy_set_header If-None-Match $http_if_none_match;
proxy_set_header If-Modified-Since $http_if_modified_since;

# A missing page is the site's 404 page; S3 or the network failing is the local 50x page, never S3's XML.
proxy_intercept_errors on;
error_page 403 404 =404 /_marketing_404;
error_page 500 502 503 504 /50x.html;

# The x-amz-* names below are longer than the default hash bucket holds.
proxy_headers_hash_bucket_size 128;
proxy_hide_header Cache-Control;
proxy_hide_header Expires;
proxy_hide_header Set-Cookie;
proxy_hide_header x-amz-id-2;
proxy_hide_header x-amz-request-id;
proxy_hide_header x-amz-version-id;
proxy_hide_header x-amz-server-side-encryption;
proxy_hide_header x-amz-server-side-encryption-aws-kms-key-id;
proxy_hide_header x-amz-server-side-encryption-bucket-key-enabled;
proxy_hide_header x-amz-expiration;
proxy_hide_header x-amz-replication-status;
proxy_hide_header x-amz-storage-class;
proxy_hide_header x-amz-delete-marker;
proxy_hide_header x-amz-website-redirect-location;
proxy_hide_header x-amz-checksum-crc32;
proxy_hide_header x-amz-checksum-crc32c;
proxy_hide_header x-amz-checksum-crc64nvme;
proxy_hide_header x-amz-checksum-sha1;
proxy_hide_header x-amz-checksum-sha256;
proxy_hide_header x-amz-checksum-type;
add_header Cache-Control $marketing_cache always;
