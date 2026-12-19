# NetBox with netbox-branching, for the development stack. The plugin itself is mounted
# from the working copy, so a source change needs a restart, never a rebuild.
FROM netboxcommunity/netbox:v4.8.0-beta1

# 1.3 is the first release that runs on NetBox 4.8.
RUN uv pip install 'netboxlabs-netbox-branching>=1.3.0b1,<1.4'
